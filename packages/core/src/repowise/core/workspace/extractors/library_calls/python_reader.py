"""Python source -> :mod:`.expressions`."""

from __future__ import annotations

import ast
import re
from collections.abc import Mapping, Sequence
from dataclasses import replace
from functools import lru_cache

from repowise.core.ingestion.python_local_refs import parse_python_module

from .expressions import (
    Arm,
    Assigned,
    Branch,
    Call,
    Choice,
    Class,
    Each,
    Either,
    Equal,
    Expr,
    Function,
    Given,
    Item,
    Joined,
    Member,
    Module,
    Name,
    Table,
    Text,
    This,
    Unread,
)

_COMPREHENSIONS = (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)
_LOOPS = (ast.For, ast.AsyncFor, ast.While)
# Functions that give back the function they take, to be called the other way.
_ADAPTERS = frozenset({"async_to_sync", "sync_to_async"})
# Functions that call one they are given, and which argument that is.
_RUNNERS = {
    "to_thread": 0,
    "run_in_threadpool": 0,
    "run_sync": 0,
    "submit": 0,
    "partial": 0,
    "run_in_executor": 1,
}
# Those of them that do not give back what it returns.
_RUN_LATER = frozenset({"submit", "partial", "run_in_executor"})
# What a method's own object is renamed to, see `_mark`. A digit starts no Python name.
_THIS = "0"
# Entries of a written table above which it is data, not a choice of paths.
_MAX_ENTRIES = 200
_OWN = This()
# Arguments of ``Field`` that name the setting a field is read from.
_SETTING_NAMES = frozenset({"alias", "env", "validation_alias"})
# What gives a class a constructor with its fields as arguments.
_DATACLASS_RE = re.compile(r"dataclass|^(attrs?\.|typing\.)?(define|frozen|s|NamedTuple)\b")
_name = lru_cache(maxsize=4096)(Name)
_unread = lru_cache(maxsize=128)(Unread)


def read_python(path: str, source: str) -> Module | None:
    """*source* as a :class:`.Module`, or None when it does not parse or nests too deeply."""
    module = Module(path, Function(path, ""))
    try:
        tree = parse_python_module(source)
        for node in tree.body if tree is not None else ():
            _read(node, module, None, module.top)
    except (RecursionError, ValueError):  # generated code: thousands of terms, a huge number
        return None
    return module if tree is not None else None


def _expr(node: ast.AST | None) -> Expr:
    """*node* lowered, once: an assigned call is also a call of its own."""
    if node is None:
        return _unread("nonetype")
    known: Expr | None = getattr(node, "lowered", None)
    if known is None:
        known = node.lowered = _lower(node)  # type: ignore[attr-defined]
    return known


def _lower(node: ast.AST) -> Expr:
    match node:
        case ast.Constant(value=str() | int() as value) if not isinstance(value, bool):
            return Text(str(value))
        case ast.Constant(value=None):
            return Choice(())
        case ast.JoinedStr(values=values):
            return Joined(tuple(_expr(v) for v in values))
        case ast.FormattedValue(value=value) | ast.Await(value=value):
            return _expr(value)
        case ast.Name(id=name):
            if name == _THIS:
                return _OWN
            return _name(name) if name.isidentifier() else _unread(name[1:])
        case ast.Attribute(value=value, attr=name):
            return Member(_expr(value), name)
        case (
            ast.BinOp(left=ast.Constant(value=int()), op=ast.Add() | ast.Mod())
            | ast.BinOp(op=ast.Add(), right=ast.Constant(value=int()))
        ):
            return _unread("number")
        case ast.BinOp(left=left, op=ast.Add(), right=right):
            return Joined((_expr(left), _expr(right)))
        case ast.BinOp(left=left, op=ast.Mod(), right=right):
            values = right.elts if isinstance(right, ast.Tuple) else [right]
            return _call(Member(_expr(left), "%"), values, [], node)
        case ast.IfExp():
            return _conditional(node)
        case ast.Compare(left=left, ops=[ast.Eq()], comparators=[right]):
            return Equal(_expr(left), _expr(right))
        case ast.BoolOp(op=ast.Or(), values=values):
            return Either(tuple(_expr(v) for v in values))
        case ast.Subscript(value=value, slice=ast.Slice(lower=lower, upper=upper, step=None)):
            bounds = [bound or ast.Constant(None) for bound in (lower, upper)]
            return _call(Member(_expr(value), "slice"), bounds, [], node)
        case ast.Subscript(value=value, slice=key):
            return Item(_expr(value), _expr(key))
        case ast.UnaryOp(op=ast.USub(), operand=ast.Constant(value=int() as value)):
            return Text(str(-value))
        case ast.Dict(keys=keys, values=values) if len(values) <= _MAX_ENTRIES:
            # `**other` adds entries that are not written here.
            return Table(tuple((_expr(k), _expr(v)) for k, v in zip(keys, values, strict=True)))
        case ast.List(elts=values) | ast.Tuple(elts=values) | ast.Set(elts=values) if (
            len(values) <= _MAX_ENTRIES
        ):
            return Table(tuple((None, _expr(v)) for v in values))
        case ast.Call(func=ast.Name(id="super"), args=[]):
            return This(above=True)
        case ast.Call(func=ast.Name(id="Field"), args=args, keywords=keywords):
            default = [*args[:1], *(k.value for k in keywords if k.arg == "default")]
            return _expr(default[0]) if default else _unread("field")
        case ast.Call(func=func, args=args, keywords=keywords):
            handed = _handed_over(node)
            if handed is not None and _callee_name(node) not in _RUN_LATER:
                return handed
            return _call(_expr(func), args, keywords, node)
    return _unread(type(node).__name__.lower())


def _conditional(node: ast.IfExp) -> Expr:
    """``a if a else b`` and ``a if a is not None else b`` are ``a or b``."""
    test, negated = _test(node.test)
    options = [node.orelse, node.body] if negated else [node.body, node.orelse]
    first, second = map(_expr, options)
    if ast.dump(test) == ast.dump(options[0]):
        return Either((first, second))
    return Choice((first, second), _expr(test))


def _test(node: ast.expr) -> tuple[ast.expr, bool]:
    """The test *node* without ``not``, ``!=`` or a check for None, and whether it is the opposite."""
    match node:
        case ast.UnaryOp(op=ast.Not(), operand=test):
            return test, True
        case ast.Compare(left=test, ops=[ast.Is()], comparators=[ast.Constant(value=None)]):
            return test, True
        case ast.Compare(left=test, ops=[ast.IsNot()], comparators=[ast.Constant(value=None)]):
            return test, False
        case ast.Compare(left=left, ops=[ast.NotEq()], comparators=right):
            return ast.Compare(left, [ast.Eq()], right), True
    return node, False


def _fix(node: ast.AST) -> tuple[ast.expr, Expr] | None:
    """``if not path.startswith("/"): path = "/" + path``: *path*, and the text it always gets."""
    match node:
        case ast.If(body=[ast.Assign(targets=[target], value=value)], orelse=[]):
            given = _expr(value)
        case ast.If(body=[ast.AugAssign(target=target, op=ast.Add(), value=value)], orelse=[]):
            given = Joined((_expr(target), _expr(value)))
        case _:
            return None
    test, negated = _test(node.test)
    match _expr(test):
        case Call(callee=Member(of=read, name="startswith" | "endswith")) if read == _expr(target):
            options = (read, given) if negated else (given, read)
            return target, Choice(options, _expr(test))
    return None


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


def _call(
    callee: Expr, args: Sequence[ast.expr | None], keywords: list[ast.keyword], node: ast.expr
) -> Call:
    starred = next((i for i, a in enumerate(args) if isinstance(a, ast.Starred)), len(args))
    return Call(
        callee,
        tuple(_expr(a) for a in args[:starred]),
        {k.arg or "**": _expr(k.value) for k in keywords}
        | ({"*": _expr(args[starred])} if starred < len(args) else {}),
        (node.lineno, node.end_lineno or node.lineno),
    )


def _callee_name(node: ast.Call) -> str:
    match node.func:
        case ast.Name(id=name) | ast.Attribute(attr=name):
            return name
    return ""


def _handed_over(node: ast.Call) -> Call | None:
    """The call *node* has something else make: ``to_thread(f, x)``, ``async_to_sync(f)(x)``."""
    args = node.args
    match node.func:
        case ast.Call(func=ast.Name(id=name), args=[of]) if name in _ADAPTERS:
            pass
        case _ if (name := _callee_name(node)) in _RUNNERS and len(args) > _RUNNERS[name]:
            of, args = args[_RUNNERS[name]], args[_RUNNERS[name] + 1 :]
        case _:
            return None
    if not isinstance(of, (ast.Name, ast.Attribute)):
        return None
    return replace(_call(_expr(of), args, node.keywords, node), handed=True)


def _import(node: ast.Import | ast.ImportFrom, fn: Function) -> None:
    if isinstance(node, ast.Import):
        for a in node.names:
            top = a.name.partition(".")[0]
            fn.imports[a.asname or top] = (a.name if a.asname else top, None)
        return
    source = node.module or ""
    if node.level:
        package = fn.path.split("/")[: -node.level]
        source = ".".join([*package, *([source] if source else [])])
    for a in node.names:
        fn.imports[a.asname or a.name] = (source, a.name)


def _assign(
    target: ast.expr, value: Expr, line: int, module: Module, cls: Class | None, fn: Function
) -> None:
    match target:
        case ast.Tuple(elts=parts) | ast.List(elts=parts):
            for i, part in enumerate(parts):
                _assign(part, Item(value, Text(str(i))), line, module, cls, fn)
        case ast.Name(id=name) if cls is not None:
            cls.fields.setdefault(name, []).append(Given(None, line, value))
        case ast.Name(id=name):
            fn.assigned.setdefault(name, []).append(Assigned(line, value))
        case ast.Attribute(value=ast.Name(id=owner), attr=name) if owner == _THIS and fn.owner:
            fn.owner.fields.setdefault(name, []).append(Given(fn, line, value))
            fn.assigned.setdefault(f".{name}", []).append(Assigned(line, value))
        case ast.Subscript(value=of, slice=ast.Constant(value=str() as key)):
            if isinstance(of, ast.Attribute) and of.attr == "config":
                module.config.setdefault(key, []).append((fn, value))


def _read(node: ast.AST, module: Module, cls: Class | None, fn: Function) -> None:
    """Record what *node* declares, assigns, returns and calls, in *fn* or the body of *cls*."""
    match node:
        case ast.Import() | ast.ImportFrom():
            _import(node, fn)
        case ast.ClassDef():
            found = Class(node.name, module.path, tuple(_expr(b) for b in node.bases))
            made = [ast.unparse(x) for x in (*node.decorator_list, *node.bases)]
            found.is_dataclass = any(_DATACLASS_RE.search(name) for name in made)
            module.classes[node.name] = found
            found.setting_prefix = _setting_prefix(node, found, module)
            for child in node.body:
                if found.setting_prefix is not None and isinstance(child, ast.AnnAssign):
                    _read_setting(child, found.setting_prefix, module, found, fn)
                else:
                    _read(child, module, found, fn)
            return
        case ast.FunctionDef() | ast.AsyncFunctionDef():
            _function(node, module, cls, fn)
            return
        case ast.Assign(targets=targets, value=value):
            for target in targets:
                _assign(target, _expr(value), node.lineno, module, cls, fn)
        case ast.AnnAssign(target=target, value=ast.expr() as value):
            _assign(target, _expr(value), node.lineno, module, cls, fn)
        case ast.NamedExpr(target=target, value=value):
            _assign(target, _expr(value), node.lineno, module, None, fn)
        case ast.AugAssign(target=target, op=ast.Add(), value=value):
            joined = Joined((_expr(target), _expr(value)))
            _assign(target, joined, node.lineno, module, cls, fn)
        case ast.AugAssign(target=target):
            _assign(target, _unread("value"), node.lineno, module, cls, fn)
        case ast.For(target=target, iter=source) | ast.AsyncFor(target=target, iter=source):
            _loop(target, source, node.lineno, module, cls, fn)
        case ast.withitem(context_expr=value, optional_vars=ast.expr() as target):
            _assign(target, _expr(value), value.lineno, module, cls, fn)
        case ast.Return(value=ast.expr() as value):
            fn.returns.append(Assigned(node.lineno, _expr(value)))
        case ast.Call():
            if isinstance(call := _expr(node), Call):  # not `super()`
                fn.calls.append(call)
            if _callee_name(node) in _RUN_LATER and (handed := _handed_over(node)) is not None:
                fn.calls.append(handed)
        case ast.Lambda(args=args):
            _mark(node, {a.arg: f"0{a.arg}" for a in ast.walk(args) if isinstance(a, ast.arg)})
        case _ if isinstance(node, _COMPREHENSIONS):
            targets = [n for g in node.generators for n in ast.walk(g.target)]
            _mark(node, {n.id: f"0{n.id}" for n in targets if isinstance(n, ast.Name)})
        case ast.If() if (fixed := _fix(node)) is not None:
            _assign(fixed[0], fixed[1], node.lineno, module, cls, fn)
            for child in (node.test, node.body[0].value):  # type: ignore[attr-defined]
                _read(child, module, cls, fn)
            return
    if (branch := _branch(node)) is not None:
        fn.branches.append(branch)
    for child in ast.iter_child_nodes(node):
        _read(child, module, cls, fn)


def _setting_prefix(node: ast.ClassDef, cls: Class, module: Module) -> str | None:
    """What the environment puts in front of the names of *cls*'s fields.

    None when *cls* does not extend ``BaseSettings``, and when its prefix is not
    written in this file: a setting under a wrong name is worse than none.
    """
    of_bases = [_base_prefix(base, module) for base in cls.bases]
    settings = any(
        prefix is not None or (isinstance(base, (Name, Member)) and base.name.endswith("Settings"))
        for base, prefix in zip(cls.bases, of_bases, strict=True)
    )
    if not settings:
        return None
    for found in ast.walk(node):
        match found:
            case (
                ast.keyword(arg="env_prefix", value=value)
                | ast.Assign(targets=[ast.Name(id="env_prefix")], value=value)
            ):
                return _written(value)
            case ast.Dict(keys=keys, values=values):
                for key, value in zip(keys, values, strict=True):
                    if key is not None and _written(key) == "env_prefix":
                        return _written(value)
    return next((prefix for prefix in of_bases if prefix is not None), None)


def _base_prefix(base: Expr, module: Module) -> str | None:
    if isinstance(base, (Name, Member)) and base.name == "BaseSettings":
        return ""
    declared = module.classes.get(base.name) if isinstance(base, Name) else None
    return declared.setting_prefix if declared is not None else None


def _written(node: ast.expr) -> str | None:
    """The text *node* is, when it is written there."""
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _read_setting(
    node: ast.AnnAssign, prefix: str, module: Module, cls: Class, fn: Function
) -> None:
    """A field of a settings class: the environment gives it, else the value written here."""
    if not isinstance(node.target, ast.Name) or node.value is None:
        return
    name: str | None = f"{prefix}{node.target.id}"
    for keyword in node.value.keywords if isinstance(node.value, ast.Call) else ():
        if keyword.arg in _SETTING_NAMES:
            name = _written(keyword.value)
    value = _expr(node.value)
    if name is not None:
        value = Call(Name("getenv"), (Text(name.upper()), value), {}, (0, 0))
    _assign(node.target, value, node.lineno, module, cls, fn)


def _loop(
    target: ast.expr, source: ast.expr, line: int, module: Module, cls: Class | None, fn: Function
) -> None:
    """What ``for target in source`` gives *target*, out of ``.items()`` and ``enumerate()``."""
    match target, source:
        case (
            ast.Tuple(elts=[key, value]),
            ast.Call(func=ast.Attribute(value=of, attr="items"), args=[]),
        ):
            # The two change together, so with the value read the key is not.
            of_key = Each(_expr(of)) if _ignored(value) else _unread("key")
            _assign(key, of_key, line, module, cls, fn)
            _assign(value, Item(_expr(of), _unread("each")), line, module, cls, fn)
        case ast.Tuple(elts=[_, value]), ast.Call(func=ast.Name(id="enumerate"), args=[of, *_]):
            _assign(value, Each(_expr(of)), line, module, cls, fn)
        case _:
            _assign(target, Each(_expr(source)), line, module, cls, fn)


def _ignored(target: ast.expr) -> bool:
    return isinstance(target, ast.Name) and target.id.startswith("_")


def _branch(node: ast.AST) -> Branch | None:
    match node:
        case ast.If(body=body, orelse=orelse):
            test, negated = _test(node.test)
            arms = (_arm(body), *([_arm(orelse)] if orelse else []))
            return Branch(arms, bool(orelse), _expr(test), negated)
        case ast.Match(cases=cases):
            last = cases[-1]
            rest = isinstance(last.pattern, ast.MatchAs) and last.pattern.pattern is None
            return Branch(tuple(_arm(c.body) for c in cases), rest and last.guard is None)
        case ast.ExceptHandler(body=body):
            return Branch((_arm(body),), False)
        case _ if isinstance(node, _LOOPS):
            return Branch((_arm(node.body),), False)
    return None


def _arm(body: list[ast.stmt]) -> Arm:
    return Arm(body[0].lineno, body[-1].end_lineno or 0, _leaves(body))


def _leaves(body: list[ast.stmt]) -> bool:
    match body[-1]:
        case ast.Return() | ast.Raise():
            return True
        case ast.If(body=then, orelse=orelse):
            return bool(orelse) and _leaves(then) and _leaves(orelse)
    return False


def _mark(node: ast.AST, names: Mapping[str, str]) -> None:
    """Rename *names* inside *node*, which binds them to values of its own.

    A digit in front makes one that is no other variable's.
    """
    for found in ast.walk(node) if names else ():
        if isinstance(found, ast.Name) and found.id in names:
            found.id = names[found.id]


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
    fn.constructs = cls is not None and node.name == "__init__"
    a = node.args
    names = [*a.posonlyargs, *a.args]
    defaults = [*[None] * (len(names) - len(a.defaults)), *a.defaults, *a.kw_defaults]
    params = list(zip([*names, *a.kwonlyargs], defaults, strict=True))
    marks = {arg.arg: f"0{arg.arg}" for arg in (a.vararg, a.kwarg) if arg}
    if cls is not None and names and "staticmethod" not in decorators:
        marks[params.pop(0)[0].arg] = _THIS
    fn.positional = len(params) - len(a.kwonlyargs)
    _mark(node, marks)
    fn.params = {arg.arg: _expr(default) if default else None for arg, default in params}
    fn.types = {arg.arg: _type(arg.annotation) for arg, _ in params if arg.annotation}
    module.functions.append(fn)
    if cls is not None:
        cls.methods[node.name] = fn
    for child in node.body:
        _read(child, module, None, fn)
    if cls is not None and any(d.endswith("property") for d in decorators):
        given = [Given(fn, r.line, r.value) for r in fn.returns]
        cls.fields.setdefault(node.name, []).extend(given)
