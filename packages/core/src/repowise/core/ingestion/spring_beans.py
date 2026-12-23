"""The owner of Spring's beans and their injection.

:func:`read` gives the declarations of one Java file that may carry a label (a bean name, a
``@Qualifier`` or ``@Named`` value) and its injection points, and :func:`bindings` the ``@Bean``
method Spring injects at each point of a repository.

Ceilings, by what the code looks like:

- A point gets a bean only by a literal ``@Qualifier`` or ``@Named`` value that exactly one
  declaration of the repository carries, as a bean name or a qualifier, and that declaration is a
  ``@Bean`` method of the point's own type. A point with no qualifier, ``@Primary``, the name of
  the point and a bean of a subtype give no bean. A ``@Bean`` method with both ``@Qualifier`` and
  ``@Named`` is the bean of no point, and still carries both labels. A point that Spring cannot
  fill, so that the application does not start, may still get a bean, and so may a point of a
  class that no scan of an application reaches.
- A point whose type has type arguments, is an array, a collection, an ``Optional`` or a provider,
  or that carries an annotation other than ``@Autowired``, ``@Inject``, ``@Qualifier``,
  ``@Named``, ``@Lazy`` and ``@NonNull``, gets no bean. Neither does a ``@Bean`` method with an
  element other than ``name``, ``value``, ``initMethod`` and ``destroyMethod``, and a ``@Bean``
  method whose type has type arguments may be the bean of no point. A field whose array is
  written after its name, ``Client client[]``, is read as one of the element type: the bean given
  is the one the array Spring injects holds.
- Where a configuration overrides a ``@Bean`` method without ``@Bean``, the method given is the one
  that carries ``@Bean``, not the override Spring calls.
- A bean whose label is not read is ignored. Where it carries the label of a point, Spring does not
  start, or chooses between the two beans (by ``@Primary``, by the name of the point, or as the
  later of one bean name), and the bean given may be wrong. Such a bean is one whose name or
  qualifier is no string literal (``@Bean(NAME)``), one that a Kotlin, Groovy, Scala or XML file
  declares, one that the repository registers in code (``registerBean``, an
  ``ImportBeanDefinitionRegistrar``, an ``ImportSelector``), one that gets ``@Bean`` or
  ``@Qualifier`` through an annotation of the repository, one that a stereotype names through
  ``@AliasFor`` on an element other than ``value``, or one that a library on the class path
  declares. An annotation that a Kotlin file declares is not read either.
- A label is compared as written: one with an escape is another label than the text it stands for.
- A file whose Spring annotations are all written with a space or a comment after ``@``, which
  Java allows, is not read, nor is an annotation of the repository declared so: a bean declared
  there is hidden, and the bean given may be wrong.
- A declaration in a part of a file that the Java grammar cannot read is hidden, and the bean
  given may be wrong.
- The points read are the parameters of the constructor Spring uses and the fields with
  ``@Autowired`` or ``@Inject``, of a class that is not abstract. ``@Resource``, setters, the
  parameters of ``@Bean`` and ``@Autowired`` methods, the constructor of a record, the constructor
  Lombok makes, an explicit constructor beside a Lombok constructor annotation, inherited fields
  and a point with ``@Autowired(required = false)`` are not read.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Container, Mapping
from typing import Any, NamedTuple

from tree_sitter import Parser

from .decorator_names import decorator_bases
from .extractors.helpers import node_text
from .extractors.synthetic_symbols.lombok import (
    _TYPE_DECLARATIONS,
    _annotation_nodes,
    _argument,
    _class_fields,
    _constructors_asked,
    _modifiers,
)
from .languages.receiver_types import _is_java_array
from .meta_annotations import MetaAnnotations
from .parser.grammars import _get_language
from .type_names import bare_type_name

#: The stereotypes of Spring's component scan, as ``framework_edges/spring.py`` reads them.
COMPONENTS = (
    "Component",
    "Service",
    "Repository",
    "Controller",
    "RestController",
    "Configuration",
    "ControllerAdvice",
    "RestControllerAdvice",
)
#: Every annotation that makes a class a bean of the scan. The annotations that keep a symbol alive
#: are another list, in ``analysis/dead_code/constants.py``.
STEREOTYPES = frozenset(
    (
        *COMPONENTS,
        "SpringBootApplication",
        "SpringBootConfiguration",
        "TestConfiguration",
        "Named",
        "ManagedBean",
    )
)
#: The stereotypes that carry ``@Component``: an annotation of the repository that carries one is a
#: stereotype too, as Spring's scan reads ``@Named`` and ``@ManagedBean`` only where they are written.
WITH_COMPONENT = STEREOTYPES - {"Named", "ManagedBean"}
QUALIFIERS = frozenset(("Qualifier", "Named"))
#: The annotations a file must hold to declare a label or a point.
ANNOTATIONS = STEREOTYPES | QUALIFIERS | {"Bean"}
_TYPES = _TYPE_DECLARATIONS | {"annotation_type_declaration"}
_NAMED = ("class_declaration", "record_declaration")
_WALK = _TYPES | {
    "program",
    "class_body",
    "interface_body",
    "enum_body",
    "enum_body_declarations",
    "annotation_type_body",
}
_BEAN_ELEMENTS = ("name", "value", "initMethod", "destroyMethod")
_INJECT = frozenset(("Autowired", "Inject"))
# Annotations of a point that leave its bean as it is; any other may be a qualifier of the repository's own.
_POINT_ANNOTATIONS = _INJECT | QUALIFIERS | {"Lazy", "NonNull", "Nonnull"}
_MANY = frozenset(
    (
        "List",
        "Set",
        "Map",
        "Collection",
        "Optional",
        "ObjectProvider",
        "Provider",
        "Iterable",
        "Stream",
    )
)
_Holders = tuple[frozenset[str], ...]


class Declaration(NamedTuple):
    """A type with annotations, or a ``@Bean`` method.

    A name, a qualifier or a value that is not read is None, the label of no point. *values* are
    the ``value`` of each other annotation, as a stereotype of the repository's own may name the
    bean. *builds*: Spring may call the ``@Bean`` method for its bean (it has no element that takes
    it out of autowiring). *inner_of*: for a member class that is not static, the annotations of
    each class that holds it, out to the first that is static or top level.
    """

    names: tuple[str | None, ...]
    qualifiers: tuple[str | None, ...]
    notes: frozenset[str]
    values: tuple[tuple[str, str | None], ...]
    line: int = 0
    method: str | None = None
    type: str = ""
    builds: bool = False
    inner_of: _Holders = ()


class Point(NamedTuple):
    """An injection point of a class; *qualifier* is None where no literal one settles it.

    *constructor* is the line of the constructor of a constructor parameter, None for a field;
    *inner_of* is as for :class:`Declaration`, of the point's class.
    """

    cls: str
    class_notes: frozenset[str]
    line: int
    type: str
    qualifier: str | None
    constructor: int | None = None
    inner_of: _Holders = ()


def _string(node: Any, src: str) -> str | None:
    return node_text(node, src)[1:-1] if node and node.type == "string_literal" else None


def _strings(node: Any, src: str) -> list[str | None]:
    items = node.named_children if node.type == "element_value_array_initializer" else [node]
    return [_string(item, src) for item in items]


def _qualifiers(notes: dict[str, Any], src: str) -> tuple[str | None, ...]:
    values = (_argument(notes.get(n), src, "value") for n in ("Qualifier", "Named"))
    return tuple(_string(v, src) for v in values)


def _notes(node: Any, src: str) -> dict[str, Any]:
    mods = _modifiers(node)
    return _annotation_nodes(mods, src) if mods is not None else {}


def _members(decl: Any, kind: str) -> list[Any]:
    body = decl.child_by_field_name("body")
    found = list(body.named_children) if body else []
    # An enum's members sit after its constants, in one declarations node.
    found += [m for d in found if d.type == "enum_body_declarations" for m in d.named_children]
    return [m for m in found if m.type == kind]


def _typed(node: Any, src: str) -> str:
    # An array may be written after the name: ``Client client[]``.
    dimensions = node_text(node.child_by_field_name("dimensions"), src)
    return node_text(node.child_by_field_name("type"), src) + dimensions


def _bean(method: Any, bean: Any, src: str, inner_of: _Holders) -> Declaration:
    name = node_text(method.child_by_field_name("name"), src)
    args = bean.child_by_field_name("arguments")
    given = {k: v for k in _BEAN_ELEMENTS if (v := _argument(bean, src, k)) is not None}
    names = [s for k in ("name", "value") if k in given for s in _strings(given[k], src)]
    elements = sum("comment" not in a.type for a in args.named_children) if args else 0
    notes = _notes(method, src)
    typ = _typed(method, src)
    return Declaration(
        tuple(names or [name]),
        _qualifiers(notes, src),
        frozenset(notes),
        (),
        method.start_point[0] + 1,
        name,
        # An array of beans is no candidate for a point of one bean.
        "" if _is_java_array(typ, "java") else typ,
        elements == len(given),
        inner_of,
    )


def _class_names(cls: str, notes: dict[str, Any], src: str) -> tuple[str | None, ...]:
    for s in sorted(notes.keys() & STEREOTYPES):
        # The value of an advice is its base packages, and its bean name is its name.
        if (value := _argument(notes[s], src, "name" if "Advice" in s else "value")) is not None:
            found = _string(value, src)
            # An empty value names no bean, and Spring names the class.
            if found != "":
                return (found,)
    # java.beans.Introspector.decapitalize of the name with its outer classes, Outer.Inner, and a
    # dot for each $, as AnnotationBeanNameGenerator names a class.
    name = cls.replace("$", ".")
    return (name,) if name[1:2].isupper() else (name[:1].lower() + name[1:],)


def _required(notes: dict[str, Any], src: str) -> bool:
    # With no candidate, Spring leaves a point that is not required empty and starts.
    value = _argument(notes.get("Autowired"), src, "required")
    return value is None or node_text(value, src) == "true"


def _points(
    decl: Any, cls: str, notes: dict[str, Any], inner_of: _Holders, src: str
) -> list[Point]:
    def point(annotations: dict[str, Any], typ: str, constructor: int | None = None) -> Point:
        open_ = (
            "<" in typ
            or _is_java_array(typ, "java")
            or bare_type_name(typ) in _MANY
            or annotations.keys() - _POINT_ANNOTATIONS
            or not _required(annotations, src)
        )
        found = () if open_ else filter(None, _qualifiers(annotations, src))
        # Spring injects only a bean that carries every value, so the one carrier of any value is the only candidate.
        line, qualifier = decl.start_point[0] + 1, next(iter(found), None)
        return Point(cls, frozenset(notes), line, typ, qualifier, constructor, inner_of)

    points = [
        point(f.annotations, f.type_text)
        for f in _class_fields(decl, src)
        if f.annotations.keys() & _INJECT and not f.is_static
    ]
    ctors = _members(decl, "constructor_declaration")
    # A constructor Lombok makes is a second one, and Spring then uses neither without @Autowired.
    made = any(constructor for *_, constructor in _constructors_asked(decl, notes))
    chosen = [c for c in ctors if "Autowired" in _notes(c, src)] or ([] if made else ctors)
    if len(chosen) == 1 and _required(_notes(chosen[0], src), src):
        line = chosen[0].start_point[0] + 1
        params = getattr(chosen[0].child_by_field_name("parameters"), "named_children", ())
        points += [
            point(_notes(p, src), _typed(p, src), line)
            for p in params
            if p.type == "formal_parameter"
        ]
    return points


def _type(
    node: Any,
    host: _Holders,
    outer: str,
    src: str,
    declarations: list[Declaration],
    points: list[Point],
) -> tuple[_Holders, str]:
    notes = _notes(node, src)
    cls = node_text(node.child_by_field_name("name"), src)
    full = f"{outer}.{cls}" if outer else cls
    is_class = node.type == "class_declaration"
    kinds = {c.type for c in getattr(_modifiers(node), "children", ())}
    # A member class of an interface is static; that of a class, an enum or a record is not, unless
    # it says so.
    inner_of = host if is_class and "static" not in kinds else ()
    # An annotation type is no bean.
    if notes and node.type != "annotation_type_declaration":
        values = tuple(
            (n, _string(_argument(a, src, "value"), src))
            for n, a in notes.items()
            if n not in ANNOTATIONS
        )
        names = _class_names(full, notes, src) if node.type in _NAMED else ()
        declarations.append(Declaration(names, _qualifiers(notes, src), frozenset(notes), values))
        # Spring's scan registers no abstract class.
        if is_class and "abstract" not in kinds:
            points.extend(_points(node, cls, notes, inner_of, src))
    for method in _members(node, "method_declaration"):
        if "Bean" in (found := _notes(method, src)):
            declarations.append(_bean(method, found["Bean"], src, inner_of))
    statics = node.type in ("interface_declaration", "annotation_type_declaration")
    # Spring's scan registers no member class of an abstract class.
    held = frozenset() if "abstract" in kinds else frozenset(notes)
    return () if statics else (held, *inner_of), full


def read(text: str) -> tuple[tuple[Declaration, ...], tuple[Point, ...]]:
    """The declarations that may carry a label, and the injection points, of the Java file *text*."""
    language = _get_language("java")
    if language is None or "@" not in text:
        return (), ()
    declarations: list[Declaration] = []
    points: list[Point] = []
    stack = [(Parser(language).parse(text.encode("utf-8", "replace")).root_node, (), "")]
    while stack:
        node, host, outer = stack.pop()
        if node.type in _TYPES:
            host, outer = _type(node, host, outer, text, declarations, points)
        # Spring's scan registers no class of a method or of an anonymous or enum constant body.
        if node.type in _WALK:
            stack.extend((child, host, outer) for child in reversed(node.named_children))
    return tuple(declarations), tuple(points)


def _labels(d: Declaration, stereotypes: frozenset[str]) -> set[str | None]:
    found = {*d.qualifiers}
    if d.method is not None or d.notes & (STEREOTYPES | stereotypes):
        found.update(d.names, (v for n, v in d.values if n in stereotypes))
    return found


def _hosted(inner_of: _Holders, stereotypes: frozenset[str]) -> bool:
    # Spring registers a member class that is not static only from a class it registers that carries
    # @Component, which @Named and @ManagedBean do not.
    return all(notes & (WITH_COMPONENT | stereotypes) for notes in inner_of)


def _injected(
    point: Point,
    stereotypes: frozenset[str],
    carriers: list[tuple[str, Declaration, frozenset[str]]],
) -> tuple[str, Declaration] | None:
    # A member class that is not static is registered only as a class that carries @Component.
    scanned = WITH_COMPONENT if point.inner_of else STEREOTYPES
    registered = point.class_notes & (scanned | stereotypes) and _hosted(
        point.inner_of, stereotypes
    )
    if not point.qualifier or not registered or len(carriers) != 1:
        return None
    path, bean, own = carriers[0]
    found = bean.builds and _hosted(bean.inner_of, own) and bean.type
    # Spring compares @Qualifier and @Named apart, so a bean with both may match a point by either.
    return (path, bean) if found and not bean.notes >= QUALIFIERS else None


def _own_stereotypes(texts: Mapping[str, str]) -> dict[str, frozenset[str]]:
    # Per file, the repository's own annotations that carry a stereotype of @Component, as the file
    # can mean them.
    def carries(blobs: list[str], seen: frozenset[str]) -> bool:
        # Spring's scan reads no annotation that is not retained at run time.
        known = (bare_type_name(b) in WITH_COMPONENT or b in seen for b in decorator_bases(blobs))
        return "RUNTIME" in " ".join(blobs) and any(known)

    meta = MetaAnnotations({p: t.encode("utf-8", "replace") for p, t in texts.items()}, carries)
    return {
        p: frozenset(
            bare_type_name(n) for n in meta.visible_in(p) if "." not in n or f"@{n}" in text
        )
        for p, text in texts.items()
    }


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
    own = _own_stereotypes(texts)
    names = "|".join(map(re.escape, ANNOTATIONS.union(*own.values())))
    gate = re.compile(rf"@(?:[\w.]+\.)?(?:{names})\b")
    found = {path: read_file(path, text) for path, text in texts.items() if gate.search(text)}
    carriers: dict[str | None, list[tuple[str, Declaration, frozenset[str]]]] = {}
    for path, (declarations, _) in found.items():
        for declaration in declarations:
            for label in _labels(declaration, own[path]):
                carriers.setdefault(label, []).append((path, declaration, own[path]))
    bound = []
    for path, (_, points) in found.items():
        for point in points:
            # A bean of a test file is in no context of main code.
            candidates = [
                c for c in carriers.get(point.qualifier, ()) if path in tests or c[0] not in tests
            ]
            chosen = _injected(point, own[path], candidates)
            if chosen is not None and same_type(path, point, *chosen):
                bound.append((path, point, *chosen))
    return bound
