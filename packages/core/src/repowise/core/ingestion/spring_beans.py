"""The owner of Spring's beans and their injection.

:func:`read` gives the declarations of one Java file that may carry a label (a bean name, a
``@Qualifier`` or ``@Named`` value) and its injection points, :func:`labels` the labels of one
declaration, and :func:`injected` the ``@Bean`` method Spring injects at a point.

Ceilings, by what the code looks like:

- A point gets a bean only by a literal ``@Qualifier`` or ``@Named`` value that exactly one
  declaration of the repository carries, as a bean name or a qualifier, and that declaration is a
  ``@Bean`` method of the point's own type. A point with no qualifier, ``@Primary``, the name of
  the point and a bean of a subtype give no bean. A ``@Bean`` method with both ``@Qualifier`` and
  ``@Named`` is the bean of no point, and still carries both labels.
- A point whose type has type arguments, is an array, a collection, an ``Optional`` or a provider,
  or that carries an annotation other than ``@Autowired``, ``@Inject``, ``@Qualifier``,
  ``@Named``, ``@Lazy`` and ``@NonNull``, gets no bean. Neither does a ``@Bean`` method with an
  element other than ``name``, ``value``, ``initMethod`` and ``destroyMethod``, though Spring
  still injects one with ``defaultCandidate = false`` at a qualified point.
- Where a configuration overrides a ``@Bean`` method without ``@Bean``, the method given is the one
  that carries ``@Bean``, not the override Spring calls.
- A bean that no Java declaration of the repository shows may carry the same label, and win over
  the repository's or be a second candidate: the bean given is then wrong. Such a bean is one a
  library on the class path declares, one the repository registers in code (``registerBean``,
  ``registerSingleton``, ``registerBeanDefinition``), one of a registrar that extends a library
  class, one a stereotype of the repository names through ``@AliasFor`` on an element other
  than ``value``, one of an XML file that the code loads otherwise than by ``@ImportResource``,
  or one a Groovy or Scala file declares.
- A name or a qualifier that is no string literal, an ``@ImportResource``, or an annotation of the
  repository's own that carries ``@Qualifier`` or ``@Bean``, may hide any label: the repository gets
  no bean.
- The points read are the parameters of the constructor Spring uses and the fields with
  ``@Autowired`` or ``@Inject``, of a class that is not abstract. ``@Resource``, setters, the
  parameters of ``@Bean`` and ``@Autowired`` methods, the constructor of a record, the constructor
  Lombok makes, an explicit constructor beside a Lombok constructor annotation, inherited fields
  and a point with ``@Autowired(required = false)`` are not read.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, NamedTuple

from tree_sitter import Parser

from .extractors.helpers import node_text
from .extractors.synthetic_symbols.lombok import (
    _TYPE_DECLARATIONS,
    _XARGS,
    _annotation_nodes,
    _argument,
    _class_fields,
    _modifiers,
)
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
#: The annotations a file must hold to declare a label or a point, or to hide one.
ANNOTATIONS = STEREOTYPES | QUALIFIERS | {"Bean", "ImportResource"}
_TYPES = _TYPE_DECLARATIONS | {"annotation_type_declaration"}
_NAMED = ("class_declaration", "record_declaration")
_BODIES = ("program", "class_body", "interface_body", "enum_body", "annotation_type_body")
_WALK = _TYPES | {*_BODIES, "enum_body_declarations"}
_LOMBOK = _XARGS | {"Data"}
_BEAN_ELEMENTS = ("name", "value", "initMethod", "destroyMethod")
_INJECT = frozenset(("Autowired", "Inject"))
# Annotations of a point that leave its bean as it is; any other may be a qualifier of the repository's own.
_POINT_ANNOTATIONS = frozenset((*_INJECT, "Qualifier", "Named", "Lazy", "NonNull", "Nonnull"))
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


@dataclass(frozen=True)
class Declaration:
    """A type with annotations, or a ``@Bean`` method."""

    #: The bean names, None where one is no literal.
    names: tuple[str, ...] | None
    #: The values of ``@Qualifier`` and ``@Named``, None where one is no literal.
    qualifiers: tuple[str, ...] | None
    notes: frozenset[str]
    #: The literal ``value`` of each other annotation, None where it is no literal: the name a
    #: stereotype of the repository's own may give the bean.
    values: tuple[tuple[str, str | None], ...]
    line: int = 0
    method: str | None = None
    type: str = ""
    #: Whether Spring may call the ``@Bean`` method for its bean (no element that takes it out of autowiring).
    builds: bool = False
    #: Where the class is a member class that is not static: the annotations of each class that holds
    #: it, out to the first that is static or top level.
    inner_of: tuple[frozenset[str], ...] | None = None


class Point(NamedTuple):
    """An injection point; ``qualifier`` is None where no literal qualifier settles it."""

    cls: str
    class_notes: frozenset[str]
    line: int
    type: str
    qualifier: str | None
    #: The line of the constructor of a constructor parameter; None for a field.
    constructor: int | None = None
    #: As for :class:`Declaration`, of the point's class.
    inner_of: tuple[frozenset[str], ...] | None = None


def _string(node: Any, src: str) -> str | None:
    text = node_text(node, src) if node is not None and node.type == "string_literal" else ""
    # A text block or an escape is read as no literal rather than taken as written.
    return text[1:-1] if text and "\\" not in text and not text.startswith('"""') else None


def _strings(node: Any, src: str) -> list[str] | None:
    items = node.named_children if node.type == "element_value_array_initializer" else [node]
    values = [_string(item, src) for item in items if "comment" not in item.type]
    return None if None in values else values


def _qualifiers(notes: dict[str, Any], src: str) -> tuple[str, ...] | None:
    values = [_argument(notes[n], src, "value") for n in ("Qualifier", "Named") if n in notes]
    strings = [_string(v, src) for v in values if v is not None]
    return None if None in strings else tuple(strings)


def _notes(node: Any, src: str) -> dict[str, Any]:
    mods = _modifiers(node)
    return _annotation_nodes(mods, src) if mods is not None else {}


def _members(decl: Any, kind: str) -> list[Any]:
    body = decl.child_by_field_name("body")
    return [m for m in (body.named_children if body else ()) if m.type == kind]


def _bean(
    method: Any, bean: Any, src: str, inner_of: tuple[frozenset[str], ...] | None
) -> Declaration:
    name = node_text(method.child_by_field_name("name"), src)
    args = bean.child_by_field_name("arguments")
    given = {k: v for k in _BEAN_ELEMENTS if (v := _argument(bean, src, k)) is not None}
    strings = [_strings(given[k], src) for k in ("name", "value") if k in given]
    names = None if None in strings else tuple(s for found in strings for s in found) or (name,)
    elements = sum("comment" not in a.type for a in args.named_children) if args is not None else 0
    notes = _notes(method, src)
    typ = node_text(method.child_by_field_name("type"), src)
    return Declaration(
        names,
        _qualifiers(notes, src),
        frozenset(notes),
        (),
        method.start_point[0] + 1,
        name,
        # An array of beans is no candidate for a point of one bean.
        "" if typ.endswith("]") else bare_type_name(typ),
        elements == len(given),
        inner_of,
    )


def _class_names(cls: str, notes: dict[str, Any], src: str) -> tuple[str, ...] | None:
    for s in sorted(notes.keys() & STEREOTYPES):
        # The value of an advice is its base packages, and its bean name is its name.
        if (value := _argument(notes[s], src, "name" if "Advice" in s else "value")) is not None:
            found = _string(value, src)
            # An empty value names no bean, and Spring names the class.
            if found != "":
                return (found,) if found else None
    # java.beans.Introspector.decapitalize of the name with its outer classes, Outer.Inner, as
    # AnnotationBeanNameGenerator names a class.
    return (cls,) if cls[1:2].isupper() else (cls[:1].lower() + cls[1:],)


def _required(notes: dict[str, Any], src: str) -> bool:
    # With no candidate, Spring leaves a point that is not required empty and starts.
    value = _argument(notes.get("Autowired"), src, "required")
    return value is None or node_text(value, src) == "true"


def _point(
    cls: str,
    class_notes: frozenset[str],
    line: int,
    notes: dict[str, Any],
    typ: str,
    src: str,
    constructor: int | None = None,
) -> Point:
    open_ = (
        "<" in typ
        or typ.endswith("]")
        or bare_type_name(typ) in _MANY
        or notes.keys() - _POINT_ANNOTATIONS
        or not _required(notes, src)
    )
    found = None if open_ else _qualifiers(notes, src)
    # Spring injects only a bean that carries every value, so the one carrier of any value is the only candidate.
    return Point(
        cls, class_notes, line, bare_type_name(typ), found[0] if found else None, constructor
    )


def _points(decl: Any, cls: str, notes: dict[str, Any], src: str) -> list[Point]:
    class_notes, line = frozenset(notes), decl.start_point[0] + 1
    points = [
        _point(cls, class_notes, line, f.annotations, f.type_text, src)
        for f in _class_fields(decl, src)
        if f.annotations.keys() & _INJECT and not f.is_static
    ]
    ctors = _members(decl, "constructor_declaration")
    # A constructor Lombok makes is a second one, and Spring then uses neither without @Autowired.
    chosen = [c for c in ctors if "Autowired" in _notes(c, src)] or (
        [] if notes.keys() & _LOMBOK else ctors
    )
    if len(chosen) == 1 and _required(_notes(chosen[0], src), src):
        params = chosen[0].child_by_field_name("parameters")
        for p in params.named_children if params is not None else ():
            if p.type == "formal_parameter":
                pnotes, typ = _notes(p, src), node_text(p.child_by_field_name("type"), src)
                points.append(
                    _point(cls, class_notes, line, pnotes, typ, src, chosen[0].start_point[0] + 1)
                )
    return points


def _type(
    node: Any,
    host: tuple[frozenset[str], ...] | None,
    outer: str,
    src: str,
    declarations: list[Declaration],
    points: list[Point],
) -> tuple[tuple[frozenset[str], ...] | None, str]:
    notes = _notes(node, src)
    cls = node_text(node.child_by_field_name("name"), src)
    full = f"{outer}.{cls}" if outer else cls
    is_class = node.type == "class_declaration"
    methods = [
        (m, n) for m in _members(node, "method_declaration") if "Bean" in (n := _notes(m, src))
    ]
    kinds = {c.type for c in getattr(_modifiers(node), "children", ())}
    # A member class of an interface is static; that of a class, an enum or a record is not, unless
    # it says so.
    inner_of = host if host is not None and is_class and "static" not in kinds else None
    if notes:
        values = tuple(
            (n, _string(v, src))
            for n, a in notes.items()
            if n not in ANNOTATIONS and (v := _argument(a, src, "value")) is not None
        )
        names = _class_names(full, notes, src) if node.type in _NAMED else ()
        declarations.append(Declaration(names, _qualifiers(notes, src), frozenset(notes), values))
        # Spring's scan registers no abstract class.
        if is_class and "abstract" not in kinds:
            points.extend(p._replace(inner_of=inner_of) for p in _points(node, cls, notes, src))
    declarations.extend(_bean(m, n["Bean"], src, inner_of) for m, n in methods)
    statics = node.type in ("interface_declaration", "annotation_type_declaration")
    return None if statics else (frozenset(notes), *(inner_of or ())), full


def read(text: str) -> tuple[tuple[Declaration, ...], tuple[Point, ...]]:
    """The declarations that may carry a label, and the injection points, of the Java file *text*."""
    language = _get_language("java")
    if language is None or "@" not in text:
        return (), ()
    declarations: list[Declaration] = []
    points: list[Point] = []
    stack: list[tuple[Any, tuple[frozenset[str], ...] | None, str]] = [
        (Parser(language).parse(text.encode("utf-8", "replace")).root_node, None, "")
    ]
    while stack:
        node, host, outer = stack.pop()
        if node.type in _TYPES:
            host, outer = _type(node, host, outer, text, declarations, points)
        # Spring's scan registers no class of a method or of an anonymous or enum constant body.
        if node.type in _WALK:
            stack.extend((child, host, outer) for child in reversed(node.named_children))
    return tuple(declarations), tuple(points)


def labels(
    declaration: Declaration, stereotypes: frozenset[str], qualifiers: frozenset[str]
) -> tuple[str, ...] | None:
    """The labels *declaration* carries, None where the code does not give them.

    *stereotypes* and *qualifiers* are the bare names of the repository's own annotations that carry
    a stereotype or ``@Qualifier``, as the file of *declaration* can mean them.
    """
    # An annotation type that carries @Bean makes bean methods that are not read.
    hidden = qualifiers | {"ImportResource"} | ({"Bean"} if declaration.method is None else set())
    if declaration.qualifiers is None or declaration.notes & hidden:
        return None
    found = declaration.qualifiers
    if declaration.method is not None or declaration.notes & (STEREOTYPES | stereotypes):
        if declaration.names is None:
            return None
        found += declaration.names
        for name, value in declaration.values:
            if name in stereotypes:
                if value is None:
                    return None
                found += (value,)
    return tuple(dict.fromkeys(found))


def _hosted(inner_of: tuple[frozenset[str], ...] | None, stereotypes: frozenset[str]) -> bool:
    # Spring registers a member class that is not static only from a class it registers that carries
    # @Component, which @Named and @ManagedBean do not.
    return inner_of is None or all(notes & (WITH_COMPONENT | stereotypes) for notes in inner_of)


def injected(
    point: Point,
    stereotypes: frozenset[str],
    carriers: list[tuple[str, Declaration, frozenset[str]]],
) -> tuple[str, Declaration] | None:
    """The ``@Bean`` method Spring injects at *point*, with its file, or None.

    *stereotypes* are those the point's file can mean, as for :func:`labels`. *carriers* are the
    declarations of the repository that carry the point's qualifier, each with its file and the
    stereotypes that file can mean.
    """
    # A member class that is not static is registered only as a class that carries @Component.
    scanned = STEREOTYPES if point.inner_of is None else WITH_COMPONENT
    registered = point.class_notes & (scanned | stereotypes) and _hosted(
        point.inner_of, stereotypes
    )
    if not point.qualifier or not registered or len(carriers) != 1:
        return None
    path, bean, own = carriers[0]
    # Spring compares @Qualifier and @Named apart, so a bean with both may match a point by either.
    both = bean.notes >= QUALIFIERS
    found = bean.builds and _hosted(bean.inner_of, own) and not both and bean.type == point.type
    return (path, bean) if found else None
