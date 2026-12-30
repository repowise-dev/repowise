"""The owner of Spring's beans and their injection.

:func:`read` gives the ``@Bean`` methods of one Java file with their labels and its injection
points, and :func:`bindings` the ``@Bean`` method Spring injects at each point of a repository.

Ceilings. A point is a constructor parameter or an ``@Autowired`` or ``@Inject`` field with a
literal ``@Qualifier`` or ``@Named`` value. Its bean is the one ``@Bean`` method of the point's
type among those of the repository that carry the value. ``@Primary``, the name of the point and
a subtype choose none, and a carrier of an unknown type, such as an array, leaves none. No edge
is drawn at a varargs, primitive or array point, between a raw type and a parameterized one, or
from a configuration class's field to its own ``@Bean`` method. ``@Resource``, setters, method
parameters, the constructor Lombok makes and inherited fields are not read. An edge may be wrong:

- at a point Spring does not fill (of a class that is no bean or is abstract, of a constructor
  Spring does not use), whose bean the application leaves out (a profile,
  ``autowireCandidate = false``), or with a further annotation that is a qualifier;
- at a point with two qualifiers, matched by one, where a bean that is not read carries both;
- where a bean of a subtype of the point's type carries the label too;
- where a bean that is not read carries the label: a class, a bean of a library, of a Kotlin,
  Groovy, Scala or XML file or registered in code, a name that is no plain string literal, an
  annotation of the repository that stands for ``@Bean`` or ``@Qualifier``, a part of a file the
  grammar cannot read, or a file that writes every annotation with a space or a comment after
  ``@``;
- to a ``@Bean`` method of a class that nothing registers, of an anonymous or local class, or
  that a subclass overrides without ``@Bean``;
- from a field whose array is written after its name, read as the element type.
"""

from __future__ import annotations

import itertools
import re
from collections import defaultdict
from collections.abc import Callable, Container, Mapping
from typing import Any, NamedTuple

from tree_sitter import Parser

from .extractors.helpers import node_text
from .extractors.synthetic_symbols.lombok import (
    _annotation_nodes,
    _argument,
    _class_fields,
    _modifiers,
)
from .parser.grammars import _get_language

_INJECT = frozenset(("Autowired", "Inject"))
# The declarations that hold a label or a point.
_READ = frozenset(("class_declaration", "constructor_declaration", "method_declaration"))
# What a file must hold to declare a label or a point.
_GATE_RE = re.compile(r"@(?:[\w.]+\.)?(?:Bean|Qualifier|Named)\b")


class Declaration(NamedTuple):
    """A ``@Bean`` method and its labels."""

    labels: frozenset[str]
    line: int
    method: str
    type: str


class Point(NamedTuple):
    """An injection point of the class *cls*; *qualifier* is None where it has no literal one.

    *line* is the line of the constructor for a constructor parameter, of the class for a field.
    """

    cls: str
    line: int
    type: str
    qualifier: str | None
    constructor: bool = False


def _notes(node: Any, src: str) -> dict[str, Any]:
    mods = _modifiers(node)
    return _annotation_nodes(mods, src) if mods is not None else {}


def _type(node: Any, src: str) -> str:
    return node_text(node.child_by_field_name("type"), src)


def _strings(node: Any, src: str) -> list[str]:
    # The literals of a value or of a list of values.
    items = node.named_children if node.type == "element_value_array_initializer" else [node]
    return [node_text(item, src)[1:-1] for item in items if item.type == "string_literal"]


def _values(note: Any, src: str, *keys: str) -> list[str] | None:
    # None where the annotation gives no value.
    given = [v for k in keys if (v := _argument(note, src, k)) is not None]
    return [s for v in given for s in _strings(v, src)] if given else None


def _qualifiers(notes: dict[str, Any], src: str) -> list[str]:
    return [s for n in ("Qualifier", "Named") for s in _values(notes.get(n), src, "value") or ()]


def _labels(name: str, notes: dict[str, Any], src: str) -> frozenset[str]:
    given = _values(notes["Bean"], src, "name", "value")
    return frozenset([*([name] if given is None else given), *_qualifiers(notes, src)])


def read(text: str) -> tuple[tuple[Declaration, ...], tuple[Point, ...]]:
    """The ``@Bean`` methods and the injection points of the Java file *text*."""
    language = _get_language("java")
    if language is None:
        return (), ()
    declarations: list[Declaration] = []
    points: list[Point] = []
    stack = [Parser(language).parse(text.encode("utf-8", "replace")).root_node]
    while stack:
        node = stack.pop()
        stack.extend(reversed(node.named_children))
        if node.type not in _READ:
            continue
        name, line = node_text(node.child_by_field_name("name"), text), node.start_point[0] + 1
        found: list[tuple[str, dict[str, Any]]] = []
        if node.type == "class_declaration":
            fields = _class_fields(node, text)
            injected = [f for f in fields if f.annotations.keys() & _INJECT and not f.is_static]
            found = [(f.type_text, f.annotations) for f in injected]
        elif node.type == "constructor_declaration":
            params = getattr(node.child_by_field_name("parameters"), "named_children", ())
            found = [(_type(p, text), _notes(p, text)) for p in params]
        elif "Bean" in (notes := _notes(node, text)):
            labels = _labels(name, notes, text)
            declarations.append(Declaration(labels, line, name, _type(node, text)))
        for typ, own in found:
            qualifier = next(iter(_qualifiers(own, text)), None)
            points.append(Point(name, line, typ, qualifier, node.type == "constructor_declaration"))
    return tuple(declarations), tuple(points)


def _carriers(
    found: Mapping[str, tuple[tuple[Declaration, ...], tuple[Point, ...]]],
    type_of: Callable[[str, Declaration], str | None],
    tests: Container[str],
) -> dict[tuple[str, bool], dict[str | None, list[tuple[str, Declaration]]]]:
    # By label and by whether the point is in a test file, as a bean of a test file is in no
    # context of main code; then by the type of the bean. Only labels some point asks for.
    asked = {(p.qualifier, path in tests) for path, (_, points) in found.items() for p in points}
    carriers: dict[Any, dict[str | None, list[tuple[str, Declaration]]]] = {}
    for path, (declarations, _) in found.items():
        for declaration in declarations:
            sides = {True, path in tests}
            keys = [k for k in itertools.product(declaration.labels, sides) if k in asked]
            if keys:
                bean_type = type_of(path, declaration)
                for key in keys:
                    by_type = carriers.setdefault(key, defaultdict(list))
                    by_type[bean_type].append((path, declaration))
    return carriers


def bindings(
    texts: Mapping[str, str],
    type_of: Callable[[str, Point | Declaration], str | None],
    tests: Container[str],
    read_file: Callable[[str, str], Any],
) -> list[tuple[str, Point, str, Declaration]]:
    """The ``@Bean`` method Spring injects at each point of a repository.

    Each answer is ``(path, point, path, bean)``.

    *texts* are its Java files by path. *type_of* gives the type that a point or a bean method of
    a file is declared with, or None where it is not known. *tests* are the paths of its test
    files, *read_file* reads a file as :func:`read` does, such as from a cache.
    """
    found = {path: read_file(path, text) for path, text in texts.items() if _GATE_RE.search(text)}
    # The types of a file are asked together: the caller's resolver holds one file at a time.
    carriers = _carriers(found, type_of, tests)
    bound = []
    for path, (_, points) in found.items():
        for point in points:
            by_type = carriers.get((point.qualifier, path in tests))
            # A carrier of an unknown type may be one of the point's type.
            if by_type is None or None in by_type:
                continue
            of_type = by_type.get(type_of(path, point), ())
            if len(of_type) == 1:
                bound.append((path, point, *of_type[0]))
    return bound
