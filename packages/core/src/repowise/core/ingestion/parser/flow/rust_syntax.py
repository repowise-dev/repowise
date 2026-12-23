"""Rust paths, types and generics as written, for :mod:`.rust` and :mod:`.rust_body`.

A reference is read as what it points to: ``&T``, ``*const T`` and ``T`` are one type.
Beside the shared :data:`~...type_engine.facts.TRef` forms::

    ("n", name, args, qualifier)   an argument may be ("assoc", name, TRef): ``Item = T``
    ("as", TRef, TRef or None)     the qualifier ``<T as Trait>``, or ``<T>``
    ("dyn", TRefs)                 a value known by its traits (``dyn A``, ``impl A``)
    ("infer",)  ("never",)         ``_`` and ``!``

A path is a tuple of ``(name, args)``. It starts with ``::`` where the crate is meant,
or with ``("<>", (TRef, TRef or None, borrowed))`` for a qualified type.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from ...type_engine.facts import UNREAD, Bound, TRef

SKIPPED = frozenset(
    {"line_comment", "block_comment", "attribute_item", "inner_attribute_item", "label"}
)
UNIT: TRef = ("tup", (), ())
#: Traits that add no member anybody calls.
_MARKERS = frozenset({"Send", "Sync", "Unpin", "Sized", "Copy", "UnwindSafe", "RefUnwindSafe"})
_NAMES = frozenset(
    {"identifier", "type_identifier", "primitive_type", "self", "super", "crate", "metavariable"}
)

Path = tuple[tuple[str, Any], ...]


def library(name: str, *args: TRef) -> TRef:
    """A type of the standard library, whatever the file calls so."""
    return ("n", name, args, ("n", "std", (), ("n", "::", (), None)))


def future(output: TRef) -> TRef:
    return ("dyn", (library("Future", ("assoc", "Output", output)),))


def named(node: Any) -> list[Any]:
    """The children that stand for something."""
    return [c for c in node.named_children if c.type not in SKIPPED]


class SyntaxReader:
    def __init__(self, source: bytes) -> None:
        self.source = source
        #: Where :attr:`source` starts in the file: macro arguments are read on their own.
        self.base = 0
        self.row = 0
        #: Bounds of the ``impl Trait`` parameters read so far, None where one is no
        #: type parameter.
        self._hidden: list[tuple[TRef, ...]] | None = None

    def text(self, node: Any) -> str:
        """The source of *node*; "" for a part that broken code leaves out."""
        if node is None:
            return ""
        return self.source[node.start_byte : node.end_byte].decode("utf-8", "replace")

    def line(self, node: Any) -> int:
        return int(node.start_point[0]) + 1 + self.row

    # -- Paths ---------------------------------------------------------------

    def path(self, node: Any) -> Path:
        """The segments of a path. Empty for one that broken code cut short."""
        given: tuple[TRef, ...] | None = None
        segments: list[tuple[str, Any]] = []
        while node is not None:
            if node.type == "generic_type":
                given = self.arguments(node.child_by_field_name("type_arguments"))
                node = node.child_by_field_name("type")
            elif node.type in ("scoped_identifier", "scoped_type_identifier"):
                segments.append((self.text(node.child_by_field_name("name")), given))
                given, node = None, node.child_by_field_name("path")
                if node is None:
                    segments.append(("::", None))
            elif node.type == "bracketed_type":
                segments.append(("<>", self._qualified(node)))
                break
            else:
                if node.type not in _NAMES:
                    return ()
                segments.append((self.text(node), given))
                break
        return tuple(reversed(segments))

    def _qualified(self, node: Any) -> tuple[TRef, TRef, str | None]:
        """The type and the trait of ``<Type as Trait>``, and how the type is borrowed."""
        inside = next(iter(named(node)), None)
        if inside is None or inside.type != "qualified_type":
            return self.type(inside), None, self.borrowed(inside)
        field = inside.child_by_field_name
        written = field("type")
        return self.type(written), self.type(field("alias")), self.borrowed(written)

    def _path_type(self, path: Path) -> TRef:
        read: TRef = None
        for name, given in path:
            read = ("as", *given[:2]) if name == "<>" else ("n", name, given or (), read)
        return read if read is not None else UNREAD

    # -- Types ---------------------------------------------------------------

    def borrowed(self, node: Any) -> str | None:
        """``&`` or ``&mut`` for a type written as a reference and ``*`` for a pointer,
        which :meth:`type` leaves out. Each may have an impl beside the type's own."""
        if node is None or node.type not in ("reference_type", "pointer_type"):
            return None
        if node.type == "pointer_type":
            return "*"
        return "&mut" if any(c.type == "mutable_specifier" for c in node.children) else "&"

    def type(self, node: Any) -> TRef:
        """The type *node* writes, None where nothing is written."""
        if node is None:
            return None
        field = node.child_by_field_name
        match node.type:
            case "type_identifier" | "identifier" | "scoped_type_identifier" | "scoped_identifier":
                name = self.text(node)
                return ("infer",) if name == "_" else self._path_type(self.path(node))
            case "generic_type":
                return self._path_type(self.path(node))
            case "primitive_type":
                return ("n", self.text(node), (), None)
            case "reference_type" | "pointer_type" | "higher_ranked_trait_bound":
                return self.type(field("type"))
            case "array_type":
                return ("arr", self.type(field("element")))
            case "tuple_type":
                parts = tuple(map(self.type, named(node)))
                return ("tup", parts, (None,) * len(parts))
            case "unit_type":
                return UNIT
            case "never_type":
                return ("never",)
            case "function_type":
                return self._function(node)
            case "abstract_type" | "dynamic_type" | "bounded_type":
                return self._known_by(node)
        return UNREAD

    def _function(self, node: Any) -> TRef:
        params = tuple(
            self.type(c.child_by_field_name("type") if c.type == "parameter" else c)
            for c in named(node.child_by_field_name("parameters"))
        )
        returned = node.child_by_field_name("return_type")
        return ("fn", params, self.type(returned) if returned is not None else UNIT)

    def _known_by(self, node: Any) -> TRef:
        """``impl A + B`` or ``dyn A``. One written for a parameter is a type parameter."""
        written = [node]
        abstract = False
        traits: list[Any] = []
        while written:
            part = written.pop(0)
            abstract = abstract or part.type == "abstract_type"
            if part.type == "bounded_type":
                written += named(part)
            elif part.type in ("abstract_type", "dynamic_type"):
                traits.append(part.child_by_field_name("trait"))
            else:
                traits.append(part)
        bounds = self.traits(traits)
        if len(bounds) == 1 and bounds[0] is not None and bounds[0][0] == "fn":
            return bounds[0]
        if abstract and self._hidden is not None:
            self._hidden.append(bounds)
            return ("n", f"impl#{len(self._hidden) - 1}", (), None)
        return ("dyn", bounds)

    def traits(self, nodes: Iterable[Any]) -> tuple[TRef, ...]:
        """The traits among the bounds *nodes*, those that only mark a type left out."""
        read: list[TRef] = []
        for node in nodes:
            if node is None or node.type in ("lifetime", "removed_trait_bound", "use_bounds"):
                continue
            if self.text(node) not in _MARKERS:
                read.append(self.type(node))
        return tuple(read)

    def arguments(self, node: Any) -> tuple[TRef, ...]:
        read: list[TRef] = []
        for child in named(node) if node is not None else ():
            if child.type == "type_binding":
                name = self.text(child.child_by_field_name("name"))
                read.append(("assoc", name, self.type(child.child_by_field_name("type"))))
            elif child.type == "trait_bounds":
                continue
            elif child.type != "lifetime":
                read.append(self.type(child))
        return tuple(read)

    # -- Generics --------------------------------------------------------------

    def generics(self, node: Any) -> tuple[tuple[str, ...], tuple[Bound, ...]]:
        """The type parameters *node* declares and every bound it writes. A bound on
        ``T::Item`` is kept under that name, the default of ``T`` under ``=T``."""
        names: list[str] = []
        bounds: list[Bound] = []

        def bound(name: str, written: Any) -> None:
            bounds.extend(Bound(name, t) for t in self.traits(named(written)))

        listed = node.child_by_field_name("type_parameters")
        for child in named(listed) if listed is not None else ():
            if child.type in ("type_parameter", "const_parameter"):
                names.append(self.text(child.child_by_field_name("name")))
                written = child.child_by_field_name("bounds")
                if written is not None:
                    bound(names[-1], written)
                default = child.child_by_field_name("default_type")
                if default is not None:
                    bounds.append(Bound(f"={names[-1]}", self.type(default)))
        where = next((c for c in node.children if c.type == "where_clause"), None)
        for predicate in named(where) if where is not None else ():
            left = predicate.child_by_field_name("left")
            written = predicate.child_by_field_name("bounds")
            while left is not None and left.type in ("higher_ranked_trait_bound", "reference_type"):
                left = left.child_by_field_name("type")
            if left is not None and written is not None:
                bound(self.text(left), written)
        return tuple(names), tuple(bounds)
