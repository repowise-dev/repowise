"""The owner of Spring's beans and their injection.

:func:`read` gives the ``@Bean`` methods of one Java file with their labels (a bean name, a
``@Qualifier`` or ``@Named`` value) and its injection points, and :func:`bindings` the ``@Bean``
method Spring injects at each point of a repository.

Ceilings, by what the code looks like:

- A point gets a bean only by a literal ``@Qualifier`` or ``@Named`` value that exactly one
  ``@Bean`` method of the repository carries, one of the point's own type. A point with no
  qualifier, ``@Primary``, the name of the point and a bean of a subtype give no bean.
- The points read are the parameters of a constructor and the fields with ``@Autowired`` or
  ``@Inject``. ``@Resource``, setters, the parameters of ``@Bean`` and ``@Autowired`` methods, the
  constructor Lombok makes and inherited fields are not read.
- A point that Spring does not fill may still get a bean: one of a class that is no bean of the
  application or is abstract or of a constructor Spring does not use, and one whose bean the
  application leaves out (a profile, ``autowireCandidate = false``). Another annotation at the
  point is not read, though it may be a qualifier of the repository's own.
- The type arguments of a type that the repository declares are not compared, and those of another
  type are compared as written. An array of a type that the repository declares, and a field whose
  array is written after its name, are read as the element type.
- A ``@Bean`` method of an anonymous class or of a class declared in a method, which Spring does not
  read, carries its label like any other.
- Where a configuration overrides a ``@Bean`` method without ``@Bean``, the method given is the one
  that carries ``@Bean``, not the override Spring calls.
- A bean whose label is not read is ignored. Where it carries the label of a point, Spring does not
  start, or chooses between the two beans (by ``@Primary``, by the name of the point, or as the
  later of one bean name), and the bean given may be wrong. Such a bean is one whose name or
  qualifier is no string literal (``@Bean(NAME)``), one that a Kotlin, Groovy, Scala or XML file
  declares, a class (then wrong only where the ``@Bean`` method has the label as its qualifier, or
  is left out of the application), one that the repository registers in code (``registerBean``, an
  ``ImportBeanDefinitionRegistrar``, an ``ImportSelector``), one that gets ``@Bean`` or
  ``@Qualifier`` through an annotation of the repository, and one that a library on the class path
  declares.
- A label is compared as written: one with an escape is another label than the text it stands for.
- A bean is hidden, and the bean given may be wrong, in a part of a file that the Java grammar
  cannot read, and in a file whose Spring annotations are all written with a space or a comment
  after ``@``, which Java allows.
"""

from __future__ import annotations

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


def bindings(
    texts: Mapping[str, str],
    same_type: Callable[[str, Point, str, Declaration], bool],
    tests: Container[str] = (),
    read_file: Callable[[str, str], Any] = lambda _, text: read(text),
) -> list[tuple[str, Point, str, Declaration]]:
    """The ``@Bean`` method Spring injects at each point of a repository: ``(path, point, path, bean)``.

    *texts* are its Java files by path. *same_type* tells whether the type of a point and the type
    of its bean method, as written, are one: ``(path, point, path, bean)``. *tests* are the paths
    of its test files, *read_file* reads a file as :func:`read` does, such as from a cache.
    """
    found = {path: read_file(path, text) for path, text in texts.items() if _GATE_RE.search(text)}
    # By label and by whether the point is in a test file: a bean of a test file is in no context
    # of main code.
    carriers: dict[tuple[str | None, bool], list[tuple[str, Declaration]]] = defaultdict(list)
    for path, (declarations, _) in found.items():
        for declaration in declarations:
            for label in declaration.labels:
                for from_test in {True, path in tests}:
                    carriers[label, from_test].append((path, declaration))
    bound = []
    for path, (_, points) in found.items():
        for point in points:
            candidates = carriers.get((point.qualifier, path in tests), ())
            if len(candidates) == 1 and same_type(path, point, *candidates[0]):
                bound.append((path, point, *candidates[0]))
    return bound
