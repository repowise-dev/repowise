"""Type values: immutable tuples, the first item naming the form.

======================================  ================================================
``None``                                not known
``("c", key, args)``                    an instance of a class
``("o", key, args)``                    the class object itself
``("v", owner, name)``                  a type parameter
``("p", base, trait, name)``            an associated type (Rust ``I::Item``)
``("u", members)``                      a union: flat, sorted, at most :data:`MAX_UNION`
``("a", elem)``                         an array
``("t", elems, names)``                 a tuple; a name is None where the element has none
``("f", params, ret, receiver, decl)``  a function value. *params* None: nothing is known
                                        of them, not even that any would do, so it fits
                                        many and is never the certain choice. *receiver*:
                                        its first parameter is one. *decl*: the function
                                        it came from, or None
``("y", type)``                         the class object of *type*, a value like any other
``("b", id, receiver, gives)``          a declared function, read through *receiver*.
                                        *gives*: what a decorator made it return, or None
``("d", kind, function)``               a function behind a property, or one that takes the
                                        class or nothing: ``property``, ``class``, ``static``
``("s", key, receiver)``                *receiver* as the classes above *key* see it
``("l", type, values)``                 one of the *values* of *type* that are written out
``("i", parts)``                        an intersection: a value that is each of *parts*
``("k", type)``                         a constant *type* (C++)
``("&", type, how)``                    a reference to a *type* (C++), ``&`` or ``&&``
``("m", path)``                         a module
``("n",)``                              null
``("w", bound, how)``                   a type argument that is no exact one, only among
                                        *args*: how is ``extends`` or ``super`` for a
                                        wildcard, ``raw`` where none is written, ``loose``
                                        where its language says it elsewhere
``("x", name, args)``                   a type outside the repo, by its full name if known
======================================  ================================================

A key is ``home|Qualified.Name`arity`` and means the same type in every file.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping
from typing import Any

Type = tuple[Any, ...] | None

NULL: Type = ("n",)
#: In front of an outside name that no import binds, so that it is not taken for a library's.
NO_IMPORT = "(global)."
MAX_UNION = 8
#: A type made of more parts is not known: one that doubles per line would never end.
MAX_PARTS = 200

#: The items of each form that hold types: ``(index, is a tuple of types)``.
_PARTS: dict[str, tuple[tuple[int, bool], ...]] = {
    "c": ((2, True),),
    "o": ((2, True),),
    "x": ((2, True),),
    "p": ((1, False), (2, False)),
    "u": ((1, True),),
    "a": ((1, False),),
    "t": ((1, True),),
    "f": ((1, True), (2, False)),
    "y": ((1, False),),
    "b": ((2, False), (3, False)),
    "d": ((2, False),),
    "s": ((2, False),),
    "l": ((1, False),),
    "i": ((1, True),),
    "k": ((1, False),),
    "&": ((1, False),),
    "w": ((1, False),),
}
#: The forms with type arguments, the only place where a ``w`` stands: a wildcard whose
#: bound is a type parameter may hold another one.
_APPLIED = frozenset({"c", "o", "w", "x"})


def takes(function: tuple[Any, ...], count: int) -> tuple[Type, ...]:
    """The parameter types of a function type, *count* unknown ones where they are not
    known, so that it goes with a function of any number of them."""
    return (None,) * count if function[1] is None else function[1]


def paired(f: tuple[Any, ...], g: tuple[Any, ...]) -> list[tuple[Type, Type]] | None:
    """The parameters of two function types beside each other, None where they take a
    different number."""
    first, second = takes(f, len(g[1] or ())), takes(g, len(f[1] or ()))
    return list(zip(first, second, strict=True)) if len(first) == len(second) else None


def parts(t: Type) -> Iterator[Type]:
    """The types *t* is made of."""
    if t is None:
        return
    for index, many in _PARTS.get(t[0], ()):
        if many:
            yield from t[index] or ()
        else:
            yield t[index]


def _is_fixed(t: tuple[Any, ...]) -> bool:
    """Whether *t* plainly holds no type parameter: most types are a bare name."""
    return t[0] in ("c", "x", "o") and not t[2]


def bounded(t: Type) -> Type:
    """*t*, or None where it is too large to work with."""
    if t is None or _is_fixed(t):
        return t
    pending, count = [t], 1
    while pending:
        for part in parts(pending.pop()):
            if part is not None:
                count += 1
                if not _is_fixed(part):
                    pending.append(part)
        if count > MAX_PARTS:
            return None
    return t


def rebuilt(t: tuple[Any, ...], change: Callable[[Type], Type]) -> Type:
    if t[0] == "c":
        args = tuple([change(part) for part in t[2]])
        return t if args == t[2] else ("c", t[1], args)
    new = list(t)
    for index, many in _PARTS.get(t[0], ()):
        if not many:
            new[index] = change(t[index])
        elif t[index] is not None:
            new[index] = tuple(map(change, t[index]))
    made = tuple(new)
    if made == t:
        return t
    return union(made[1]) if made[0] == "u" else made


def substitute(t: Type, bindings: Mapping[Any, Type]) -> Type:
    """*t* with each type parameter in *bindings* replaced."""
    if t is None or not bindings or _is_fixed(t):
        return t
    made = _substituted(t, bindings)
    return made if made is t else bounded(made)


def _substituted(t: Type, bindings: Mapping[Any, Type], argument: bool = False) -> Type:
    if t is None or _is_fixed(t):
        return t
    if t[0] == "v":
        made = bindings.get(t, t)
        return made if argument else bound_of(made)
    if t[0] == "c":
        args = tuple([_substituted(part, bindings, True) for part in t[2]])
        return t if args == t[2] else ("c", t[1], args)
    applied = t[0] in _APPLIED
    return rebuilt(t, lambda part: _substituted(part, bindings, applied))


def bound_of(t: Type) -> Type:
    """The type argument *t* as the type of a value: a wildcard is its bound."""
    while t is not None and t[0] == "w":
        t = t[1]
    return t


def mentions(t: Type, owner: str) -> bool:
    """Whether *t* mentions a type parameter of *owner*."""
    if t is None or _is_fixed(t):
        return False
    if t[0] == "v":
        return bool(t[1] == owner)
    # A loop, and no generator for the most usual form: this is asked for every argument.
    for part in t[2] if t[0] == "c" else parts(t):
        if part is not None and mentions(part, owner):
            return True
    return False


def parameters_in(t: Type) -> Iterator[tuple[Any, ...]]:
    """Each type parameter *t* mentions."""
    if t is not None and t[0] == "v":
        yield t
        return
    for part in parts(t):
        yield from parameters_in(part)


def erase(t: Type, owner: str) -> Type:
    """*t* with the type parameters of *owner* turned unknown."""
    if t is None or not mentions(t, owner):
        return t
    if t[0] == "v":
        return None
    return rebuilt(t, lambda part: erase(part, owner))


def is_open(t: Type) -> bool:
    """Whether *t* or a part of it is unknown."""
    if t is None or (t[0] == "f" and t[1] is None):
        return True
    return not _is_fixed(t) and any(map(is_open, parts(t)))


def agrees(a: Type, b: Type) -> bool:
    """Whether *a* and *b* are equal wherever both are known."""
    if a is None or b is None or a == b:
        return True
    if a[0] != b[0] or a[0] in ("v", "m", "n"):
        return False
    if a[0] in ("c", "o", "x") and a[1] != b[1]:
        return False
    if a[0] == "w" and a[2] != b[2]:
        return False
    if a[0] == "f":
        pairs = paired(a, b)
        return pairs is not None and all(agrees(x, y) for x, y in (*pairs, (a[2], b[2])))
    left, right = tuple(parts(a)), tuple(parts(b))
    return len(left) == len(right) and all(map(agrees, left, right))


def union(types: Iterable[Type]) -> Type:
    """The union of *types*. One unknown member makes the whole unknown."""
    flat: set[tuple[Any, ...]] = set()
    for t in types:
        if t is None:
            return None
        flat.update(t[1] if t[0] == "u" else (t,))
    if not flat or len(flat) > MAX_UNION:
        return None
    return next(iter(flat)) if len(flat) == 1 else ("u", tuple(sorted(flat, key=repr)))
