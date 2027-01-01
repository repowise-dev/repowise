"""The type a Go selector chain through package variables and struct fields holds.

Go code often reaches a method through a package-level variable and a run of
struct fields, never naming a type at the call::

    var skillsApi = v1.ApiGroupApp.SystemApiGroup.SkillsApi   // router/system/enter.go
    skillsRouter.GET("getTools", skillsApi.GetTools)           // router/system/sys_skills.go
    router.RouterGroupApp.System.InitSkillsRouter(group)       // initialize/router.go

Each name in such a chain has one static type the declarations spell: a
variable's declared type, its ``new(T)`` / ``T{}`` / ``&T{}`` initializer, or
the chain it is initialized from; a field's declared type in its struct; a
field or method an embedded struct promotes. :class:`GoSelectorTypes` follows
them hop by hop. Every hop must be unambiguous: a variable declared once in its
package, a type declared once in its directory, a field or method found at one
embedding depth only. Anything else (a call initializer, a slice or map type,
a type from another module, two promotions at one depth) refuses the chain.

The class reads source through four callbacks, so the call resolver (over
parsed files) and the route table (over the stored index) share one walk.
"""

from __future__ import annotations

import posixpath
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Generic, TypeVar

if TYPE_CHECKING:
    from tree_sitter import Node

#: How many variable and field hops one chain may take, counting the hops a
#: variable's own initializer chain adds. Bounds a cycle of initializers too.
_MAX_HOPS = 12
#: How deep embedding is searched for a promoted field or method.
_MAX_EMBED_DEPTH = 4
#: How many local ``x := y.z`` bindings one receiver may be followed through.
_MAX_LOCAL_HOPS = 4
#: Files whose function bindings stay read at once; calls resolve file by file.
_MAX_BINDING_FILES = 64

T = TypeVar("T")

#: ``(qualifier or None, type name)`` as a file writes a type.
WrittenType = tuple[str | None, str]
#: ``(package directory, type name)``: a type the repository declares.
GoType = tuple[str, str]


@dataclass(frozen=True)
class VarSpec:
    """What a variable declaration says its type is: a written type, a chain, or
    the function (``New``, ``pkg.New``) whose first result it is."""

    written: WrittenType | None = None
    chain: tuple[str, ...] | None = None
    call: tuple[str, ...] | None = None


@dataclass(frozen=True)
class Field:
    name: str
    written: WrittenType | None  # None: a type no hop can follow (slice, map, func)
    embedded: bool


@dataclass(frozen=True)
class GoFileFacts:
    """The package-level declarations of one Go file a selector walk reads."""

    imports: dict[str, str]  # local name -> import path
    #: name -> spec; None for a variable declared with no followable type, or twice.
    variables: dict[str, VarSpec | None]
    structs: dict[str, tuple[Field, ...]]  # struct type name -> fields
    types: frozenset[str]  # every type name the file declares
    interfaces: frozenset[str] = frozenset()  # the interface types among them
    #: local names of unaliased imports, read off the path rather than declared
    guessed_imports: frozenset[str] = frozenset()
    package: str = ""  # the file's package clause
    #: function name -> the type of its first result; None for one no hop can follow.
    results: dict[str, WrittenType | None] = field(default_factory=dict)


_NO_FACTS = GoFileFacts({}, {}, {}, frozenset())


def _source_tree(text: str | bytes) -> Node | None:
    from .go_interface_satisfaction import _parse_go

    return _parse_go(text if isinstance(text, bytes) else text.encode("utf-8"))


def go_file_facts(text: str | bytes) -> GoFileFacts:
    """Read *text*'s imports, package variables and struct types."""
    root = _source_tree(text)
    if root is None:
        return _NO_FACTS
    imports: dict[str, str] = {}
    guessed: set[str] = set()
    package = ""
    variables: dict[str, VarSpec | None] = {}
    structs: dict[str, tuple[Field, ...]] = {}
    types: set[str] = set()
    interfaces: set[str] = set()
    results: dict[str, WrittenType | None] = {}
    for node in root.children:
        if node.type == "package_clause":
            package = next((_text(c) for c in node.named_children), "")
        elif node.type == "import_declaration":
            for spec in _specs(node, "import_spec", "import_spec_list"):
                _add_import(spec, imports, guessed)
        elif node.type == "var_declaration":
            for spec in _specs(node, "var_spec", "var_spec_list"):
                for name, value in var_spec_values(spec):
                    variables[name] = None if name in variables else value
        elif node.type == "function_declaration":
            name_node = node.child_by_field_name("name")
            if name_node is not None:
                results[_text(name_node)] = _first_result(node)
        elif node.type == "type_declaration":
            for spec in node.children:
                if spec.type not in ("type_spec", "type_alias"):
                    continue
                name_node = spec.child_by_field_name("name")
                if name_node is None:
                    continue
                name = _text(name_node)
                types.add(name)
                body = spec.child_by_field_name("type")
                if spec.type == "type_spec" and body is not None and body.type == "struct_type":
                    structs[name] = _struct_fields(body)
                elif body is not None and body.type == "interface_type":
                    interfaces.add(name)
    return GoFileFacts(
        imports,
        variables,
        structs,
        frozenset(types),
        frozenset(interfaces),
        frozenset(guessed),
        package,
        results,
    )


def _first_result(function: Node) -> WrittenType | None:
    """The type *function* returns, the first of several (``(*Server, error)``)."""
    if function.child_by_field_name("type_parameters") is not None:
        return None  # may be one of them (``func First[T any](xs []T) T``)
    result = function.child_by_field_name("result")
    if result is not None and result.type == "parameter_list":
        first = result.named_children[0] if result.named_children else None
        result = None if first is None else first.child_by_field_name("type")
    return written_type(result) if result is not None else None


def package_variable_types(text: str) -> dict[str, str | None]:
    """``{package variable: what types it}``, ``None`` where no walk can follow it.

    Without ``_``, which declares nothing another line can read.
    """
    if "var" not in text:
        return {}
    return {
        name: None if spec is None else ".".join(part for part in (spec.chain or spec.written) if part)
        for name, spec in go_file_facts(text).variables.items()
        if name != "_"
    }


def var_spec_values(spec: Node) -> list[tuple[str, VarSpec | None]]:
    """``(name, spec)`` for each name a ``var_spec`` or ``short_var_declaration`` binds.

    A declared type types every name. Otherwise one name with one value is
    typed from it; several names (``a, b := f()``) are bound but untyped.
    """
    if spec.type == "short_var_declaration":
        left, right, type_node = (
            spec.child_by_field_name("left"),
            spec.child_by_field_name("right"),
            None,
        )
        names = [_text(n) for n in (left.named_children if left else ()) if n.type == "identifier"]
    else:
        names = [_text(n) for n in spec.children_by_field_name("name")]
        type_node = spec.child_by_field_name("type")
        right = spec.child_by_field_name("value")
    if type_node is not None:
        written = written_type(type_node)
        value = VarSpec(written=written) if written else None
        return [(name, value) for name in names]
    values = list(right.named_children) if right is not None else []
    if len(names) != 1 or len(values) != 1:
        return [(name, None) for name in names]
    return [(names[0], _value_spec(values[0]))]


#: Nodes whose identifiers a ``:=`` binds, with the field holding them.
_BINDING_LEFT = {
    "range_clause": "left",
    "receive_statement": "left",
    "type_switch_statement": "alias",
}

#: Nodes that open a scope a binding inside them is confined to.
_SCOPES = frozenset(
    {
        "block", "if_statement", "for_statement", "expression_switch_statement",
        "type_switch_statement", "select_statement", "expression_case", "type_case",
        "communication_case", "default_case", "func_literal", "function_declaration",
        "method_declaration",
    }
)  # fmt: skip


@dataclass(frozen=True)
class Binding:
    """One binding of a name: its spec, its line, and the lines its scope spans.

    *declared* types a binding whose *spec* is None: a parameter's or receiver's
    written type, or the call a local holds the first result of.
    """

    spec: VarSpec | None
    line: int
    scope: tuple[int, int]
    declared: VarSpec | None = None
    byte_span: tuple[int, int] | None = None

    def reaches(self, line: int, byte: int = 0) -> bool:
        """Whether a use can see this binding, down to the byte when known."""
        if byte > 0 and self.byte_span is not None:
            return self.byte_span[0] <= byte < self.byte_span[1]
        return self.line <= line and self.scope[0] <= line <= self.scope[1]


#: ``(first line, last line, {name: [each binding]})`` of one outermost function.
FunctionBindings = tuple[int, int, dict[str, list[Binding]]]


def function_bindings(text: str | bytes) -> tuple[FunctionBindings, ...]:
    """The bindings of each outermost function, including nested literals.

    Each binding carries its scope, so a local type, a type parameter or a
    variable hides a package name only where that binding is visible.
    """
    root = _source_tree(text)
    if root is None:
        return ()
    return tuple(
        (n.start_point[0] + 1, n.end_point[0] + 1, _bindings_in(n))
        for n in _outer_functions(root)
    )


def _outer_functions(root: Node) -> Iterator[Node]:
    """Named functions and the outermost literals in package variable initializers."""
    for node in root.named_children:
        if node.type in ("function_declaration", "method_declaration"):
            yield node
            continue
        # Skip large data initializers that cannot contain a function.
        if node.type != "var_declaration" or b"func" not in (node.text or b""):
            continue
        stack = [node]
        while stack:
            part = stack.pop()
            if part.type == "func_literal":
                yield part  # _bindings_in handles any literals nested in it.
            else:
                stack.extend(reversed(part.named_children))


def _type_parameters(function: Node) -> set[str]:
    """The type names *function* or its receiver takes: ``T`` in ``func (s *Set[T]) Add(v T)``."""
    listed = function.child_by_field_name("type_parameters")
    found = {
        _text(name)
        for declaration in (listed.named_children if listed is not None else ())
        for name in declaration.children_by_field_name("name")
    }
    stack = [function.child_by_field_name("receiver")]
    while stack:
        node = stack.pop()
        if node is None:
            continue
        if node.type == "type_arguments":
            found.update(_text(arg) for arg in node.named_children if arg.type != "comment")
        stack.extend(node.named_children)
    return found


def _bindings_in(function: Node) -> dict[str, list[Binding]]:
    bound: dict[str, list[Binding]] = {}
    parameters = _type_parameters(function)

    def add(
        name: str, spec: VarSpec | None, node: Node, declared: VarSpec | None = None
    ) -> None:
        scope = node.parent
        while scope is not None and scope.type not in _SCOPES:
            scope = scope.parent
        scope = scope or function
        span = scope.start_point[0] + 1, scope.end_point[0] + 1
        # A local starts after its declaration. In "f := f()", the call
        # still sees the outer f, even on the same line as the new binding.
        byte_span = node.end_byte, scope.end_byte
        bound.setdefault(name, []).append(
            Binding(spec, node.start_point[0] + 1, span, declared, byte_span)
        )

    # Function and receiver type parameters are in scope after the function name.
    if parameters and (name_node := function.child_by_field_name("name")) is not None:
        for name in parameters:
            add(name, None, name_node)

    maps: dict[str, WrittenType] = {}
    lookups: list[tuple[str, str]] = []
    stack = [function]
    while stack:
        node = stack.pop()
        kind = node.type
        if kind in ("function_type", "method_elem"):
            continue  # Names in a signature like var f func(x int) are not locals.
        stack.extend(node.children)
        if kind in ("var_spec", "short_var_declaration"):
            for i, (name, spec) in enumerate(var_spec_values(node)):
                add(name, spec, node, _called(node) if spec is None and i == 0 else None)
                _record_lookup(node, i, name, spec, lookups)
        elif kind in ("type_spec", "type_alias"):
            # A local type starts at its name, so T(x) is a conversion.
            for name_node in node.children_by_field_name("name"):
                add(_text(name_node), None, name_node)
        elif kind in ("parameter_declaration", "variadic_parameter_declaration", "const_spec"):
            type_node = node.child_by_field_name("type")
            written = (
                written_type(type_node)
                if type_node is not None and kind == "parameter_declaration"
                else None
            )
            if written is not None and written[0] is None and written[1] in parameters:
                written = None
            for name_node in node.children_by_field_name("name"):
                add(_text(name_node), None, node, VarSpec(written=written) if written else None)
                _record_map(node, name_node, type_node, parameters, maps)
        elif kind in _BINDING_LEFT and any(c.type == ":=" for c in node.children):
            left = node.child_by_field_name(_BINDING_LEFT[kind])
            if left is None:
                continue
            idents = [left] if left.type == "identifier" else left.named_children
            # A type switch binds its alias after the guard, inside the switch.
            guard = node.child_by_field_name("value") if kind == "type_switch_statement" else None
            for ident in idents:
                if ident.type == "identifier":
                    add(_text(ident), None, guard or node)
    _apply_map_lookups(bound, maps, lookups)
    return bound


def _record_lookup(
    node: Node, index: int, name: str, spec: VarSpec | None, lookups: list[tuple[str, str]]
) -> None:
    if index == 0 and node.type == "short_var_declaration" and spec is None:
        head = _indexed_name(node)
        if head:
            lookups.append((name, head))


def _record_map(
    node: Node, name: Node, typ: Node | None, parameters: set[str], maps: dict[str, WrittenType]
) -> None:
    if node.type != "parameter_declaration" or typ is None or typ.type != "map_type":
        return
    value = typ.child_by_field_name("value")
    element = written_type(value) if value is not None else None
    if element and (element[0] is not None or element[1] not in parameters):
        maps[_text(name)] = element


def _apply_map_lookups(
    bound: dict[str, list[Binding]],
    maps: dict[str, WrittenType],
    lookups: list[tuple[str, str]],
) -> None:
    # Wait until we know about every shadowing declaration. A short
    # declaration can reuse an existing name in a comma-ok assignment.
    for name, head in lookups:
        element = maps.get(head)
        if element is None:
            continue
        if len(bound.get(head, ())) != 1 or len(bound[name]) != 1:
            continue
        source, target = bound[head][0], bound[name][0]
        if target.byte_span and source.reaches(target.line, target.byte_span[0]):
            bound[name][0] = replace(target, spec=VarSpec(written=element))


def _indexed_name(node: Node) -> str | None:
    """The bare container of a single RHS index, including comma-ok lookups."""
    right = node.child_by_field_name("right")
    if right is None or right.named_child_count != 1:
        return None
    index = right.named_children[0]
    if index.type != "index_expression":
        return None
    head = index.child_by_field_name("operand")
    return _text(head) if head is not None and head.type == "identifier" else None


def _called(binding: Node) -> VarSpec | None:
    """The call a ``x := pkg.New(...)`` or ``x, err := New(...)`` takes its values from."""
    if binding.child_by_field_name("type") is not None:
        return None
    right = binding.child_by_field_name(
        "right" if binding.type == "short_var_declaration" else "value"
    )
    values = right.named_children if right is not None else []
    if len(values) != 1 or values[0].type != "call_expression":
        return None
    function = values[0].child_by_field_name("function")
    chain = selector_chain(function) if function is not None else None
    return VarSpec(call=chain) if chain is not None and len(chain) <= 2 else None


def written_type(node: Node) -> WrittenType | None:
    """``T``, ``*T``, ``pkg.T`` or ``*pkg.T`` as ``(qualifier, name)``; else None."""
    if node.type == "pointer_type" and node.named_children:
        node = node.named_children[0]
    if node.type == "type_identifier":
        return None, _text(node)
    if node.type == "qualified_type":
        package, name = node.child_by_field_name("package"), node.child_by_field_name("name")
        if package is not None and name is not None:
            return _text(package), _text(name)
    return None


def selector_chain(node: Node) -> tuple[str, ...] | None:
    """``a.b.c`` as ``("a", "b", "c")`` when every link is a plain name."""
    parts: list[str] = []
    while node.type == "selector_expression":
        field = node.child_by_field_name("field")
        operand = node.child_by_field_name("operand")
        if field is None or operand is None:
            return None
        parts.append(_text(field))
        node = operand
    if node.type != "identifier":
        return None
    parts.append(_text(node))
    return tuple(reversed(parts))


def _value_spec(value: Node) -> VarSpec | None:
    """The spec an initializer gives: ``new(T)``, ``T{}``, ``&T{}`` or a chain."""
    if value.type == "unary_expression" and _text(value).startswith("&"):
        operand = value.child_by_field_name("operand")
        value = operand if operand is not None else value
    if value.type == "composite_literal":
        type_node = value.child_by_field_name("type")
        written = written_type(type_node) if type_node is not None else None
        return VarSpec(written=written) if written else None
    if value.type == "call_expression":
        function = value.child_by_field_name("function")
        arguments = value.child_by_field_name("arguments")
        if function is None or _text(function) != "new" or arguments is None:
            return None
        args = arguments.named_children
        written = written_type(args[0]) if len(args) == 1 else None
        return VarSpec(written=written) if written else None
    if value.type in ("selector_expression", "identifier"):
        chain = selector_chain(value)
        return VarSpec(chain=chain) if chain else None
    return None


def _struct_fields(body: Node) -> tuple[Field, ...]:
    fields: list[Field] = []
    for decl_list in body.named_children:
        if decl_list.type != "field_declaration_list":
            continue
        for decl in decl_list.named_children:
            if decl.type != "field_declaration":
                continue
            type_node = decl.child_by_field_name("type")
            names = [_text(n) for n in decl.children_by_field_name("name")]
            written = written_type(type_node) if type_node is not None else None
            if names:
                fields.extend(Field(name, written, False) for name in names)
            elif written is not None:
                # An embedded ``Base``, ``*Base`` or ``pkg.Base`` is a field named ``Base``.
                fields.append(Field(written[1], written, True))
            else:
                # An embed no hop can follow (``Base[int]``) may still promote the
                # member, so it is kept, untyped, and stops a search at its depth.
                fields.append(Field("", None, True))
    return tuple(fields)


def _specs(node: Node, spec_type: str, list_type: str) -> list[Node]:
    out: list[Node] = []
    for child in node.children:
        if child.type == spec_type:
            out.append(child)
        elif child.type == list_type:
            out.extend(c for c in child.children if c.type == spec_type)
    return out


def _add_import(spec: Node, imports: dict[str, str], guessed: set[str]) -> None:
    path_node = spec.child_by_field_name("path")
    if path_node is None:
        return
    path = _text(path_node).strip('"`')
    name_node = spec.child_by_field_name("name")
    if name_node is not None:
        local = _text(name_node)
        if local not in ("_", "."):
            imports[local] = path
        return
    # Unaliased, the local name is whatever the package declares, which the
    # importing file does not say. Each name it may be is kept, and a chain
    # through one is followed only once the package's own clause confirms it.
    for local in _package_names_of(path):
        imports.setdefault(local, path)
        guessed.add(local)


def _package_names_of(import_path: str) -> list[str]:
    """The names a package at *import_path* may declare.

    Its last element, and the one before a major-version suffix
    (``x/foo/v2`` is ``foo``, ``gopkg.in/yaml.v3`` is ``yaml``); a directory
    named ``v1`` holding ``package v1`` keeps the first.
    """
    parts = import_path.split("/")
    names = [parts[-1]]
    if len(parts) > 1 and parts[-1][:1] == "v" and parts[-1][1:].isdigit():
        names.append(parts[-2])
    head, dot, version = parts[-1].rpartition(".")
    if dot and version[:1] == "v" and version[1:].isdigit():
        names.append(head)
    return names


def _text(node: Node) -> str:
    return node.text.decode("utf-8", "replace") if node.text else ""


class _Untyped:
    """A field found whose type no hop can follow."""


_UNTYPED = _Untyped()


class GoSelectorTypes(Generic[T]):
    """Follow Go selector chains to the type they hold, and that type's methods.

    *files_in(directory)* lists a package's Go files, *text(path)* reads one,
    *imported_dir(path, local_name)* is the repository directory the file
    imports under that name (None for a package outside the repository), and
    *method_of(directory, type, method)* is the caller's handle for the method
    the type declares itself, or None. *declared* also reads
    :attr:`Binding.declared`; the call resolver leaves those locals to its own
    typed tiers.
    """

    def __init__(
        self,
        files_in: Callable[[str], Sequence[str]],
        text: Callable[[str], str | bytes],
        imported_dir: Callable[[str, str], str | None],
        method_of: Callable[[str, str, str], T | None],
        *,
        declared: bool = False,
    ) -> None:
        self._files_in = files_in
        self._read = text
        self._imported_dir = imported_dir
        self._method_of = method_of
        self._declared = declared
        # Unbounded: a file's facts are a few small tables, and the files a
        # chain reaches (another package's ``enter.go``) are asked again and again.
        self._facts: dict[str, GoFileFacts] = {}
        self._functions: dict[str, tuple[FunctionBindings, ...]] = {}

    def facts(self, path: str) -> GoFileFacts:
        found = self._facts.get(path)
        if found is None:
            found = go_file_facts(self._read(path))
            self._facts[path] = found
        return found

    def method_at(self, path: str, line: int, expression: Sequence[str]) -> T | None:
        """The method *expression* (``v.M``, ``v.f.M``, or a local bound to one) names on *line*."""
        if len(expression) == 1:
            local = self._local(path, line, expression[0])
            chain = None if local is None else local.chain
            if chain is None or len(chain) < 2:
                return None
            expression = chain
        owner = self.receiver_type(path, line, expression[:-1])
        return None if owner is None else self.promoted_method(owner, expression[-1])

    def receiver_type(
        self, path: str, line: int, chain: Sequence[str], budget: int = _MAX_LOCAL_HOPS
    ) -> GoType | None:
        """The type *chain* holds on *line* of *path*.

        Its head is a local when exactly one binding of it in the function
        holding the line is visible there (in its scope, at or above the
        line), typed from a followable spec; any other visible binding
        refuses, since it shadows the package name. A head with no visible
        binding is a package variable or an import.
        """
        if not chain:
            return None
        bindings = self._function_at(path, line)
        if bindings is None:
            return None  # a package-level initializer: no function scope is read
        visible = [b for b in bindings.get(chain[0], ()) if b.reaches(line)]
        if not visible:
            return self.chain_type(path, chain)
        local = self._spec(visible[0]) if len(visible) == 1 else None
        if local is None or budget <= 0:
            return None
        if local.written is not None:
            owner = self.resolve_written(path, local.written)
        elif local.call is not None:
            owner = self._result_type(path, visible[0].line, local.call)
        else:
            # The chain is read where the local was bound, not where it is used:
            # a later binding of its head between the two is not what it names.
            owner = self.receiver_type(path, visible[0].line, local.chain or (), budget - 1)
        return self.walk_fields(owner, chain[1:])

    def _spec(self, binding: Binding) -> VarSpec | None:
        return binding.spec or (binding.declared if self._declared else None)

    def _result_type(self, path: str, line: int, call: tuple[str, ...]) -> GoType | None:
        """The type a call of the function *call* names on *line* returns first."""
        if self.is_local(path, line - 1, call[0]):
            return None  # a method, or a function held in a local
        package = posixpath.dirname(path) if len(call) == 1 else self.imported_package(path, call[0])
        if package is None:
            return None
        declared = [
            (file, facts.results[call[-1]])
            for file in self._files_in(package)
            if call[-1] in (facts := self.facts(file)).results
        ]
        if len(declared) != 1 or declared[0][1] is None:
            return None
        return self.resolve_written(*declared[0])

    def imported_package(self, path: str, local: str) -> str | None:
        """The repository directory *path* imports as *local*; a name guessed from
        the import path counts only when the package's own clause says it."""
        facts = self.facts(path)
        package = self._imported_dir(path, local) if local in facts.imports else None
        if package is None or local not in facts.guessed_imports:
            return package
        return package if {self.facts(p).package for p in self._files_in(package)} == {local} else None

    def is_local(self, path: str, line: int, name: str, *, byte: int = 0) -> bool:
        """Whether a binding of *name* in the function holding *line* is visible there."""
        # Two sibling literals can share a line. Only a binding whose byte
        # range contains this call can shadow it.
        return any(
            binding.reaches(line, byte)
            for bindings in self._functions_at(path, line)
            for binding in bindings.get(name, ())
        )

    def _local(self, path: str, line: int, name: str) -> VarSpec | None:
        """The spec of the one binding of *name* visible on *line*, or None."""
        found = (self._function_at(path, line) or {}).get(name, ())
        visible = [b for b in found if b.reaches(line)]
        return visible[0].spec if len(visible) == 1 else None

    def _function_at(self, path: str, line: int) -> dict[str, list[Binding]] | None:
        return next(self._functions_at(path, line), None)

    def _functions_at(self, path: str, line: int) -> Iterator[dict[str, list[Binding]]]:
        functions = self._functions.get(path)
        if functions is None:
            if len(self._functions) >= _MAX_BINDING_FILES:
                self._functions.clear()
            functions = function_bindings(self._read(path))
            self._functions[path] = functions
        for first, last, bindings in functions:
            if first > line:
                break
            if line <= last:
                yield bindings

    def chain_type(self, path: str, chain: Sequence[str], budget: int = _MAX_HOPS) -> GoType | None:
        """The type ``a.b.c`` written in *path* holds, with ``a`` a package variable
        of *path*'s package or an import of it (then ``b`` is that package's variable).
        """
        if not chain or budget <= 0:
            return None
        head, rest = chain[0], list(chain[1:])
        facts = self.facts(path)
        imported = self.imported_package(path, head)
        if imported is not None:
            if not rest:
                return None
            package, head, rest = imported, rest[0], rest[1:]
        elif head in facts.imports and head not in facts.guessed_imports:
            return None  # an import outside the repository
        else:
            package = posixpath.dirname(path)
        return self.walk_fields(self.variable_type(package, head, budget - 1), rest)

    def walk_fields(self, owner: GoType | None, fields: Sequence[str]) -> GoType | None:
        """The type reached from *owner* through *fields*, one field per hop."""
        for name in fields:
            if owner is None:
                return None
            owner = self.field_type(owner, name)
        return owner

    def variable_type(self, package: str, name: str, budget: int = _MAX_HOPS) -> GoType | None:
        """The type of the package variable *name*, declared once in *package*."""
        declared = [
            (path, facts.variables[name])
            for path in self._files_in(package)
            if name in (facts := self.facts(path)).variables
        ]
        if len(declared) != 1 or declared[0][1] is None:
            return None
        path, spec = declared[0]
        return self.spec_type(path, spec, budget)

    def spec_type(self, path: str, spec: VarSpec | None, budget: int = _MAX_HOPS) -> GoType | None:
        """The type *spec*, written in *path*, gives its variable."""
        if spec is None:
            return None
        if spec.written is not None:
            return self.resolve_written(path, spec.written)
        return self.chain_type(path, spec.chain or (), budget)

    def resolve_written(self, path: str, written: WrittenType) -> GoType | None:
        """The repository type *written* names in *path*: one declaration in its package."""
        qualifier, name = written
        package = (
            posixpath.dirname(path) if qualifier is None else self._imported_dir(path, qualifier)
        )
        if package is None or self._declaring_file(package, name) is None:
            return None
        return package, name

    def field_type(self, owner: GoType, field: str) -> GoType | None:
        """The type of *owner*'s field *field*, direct or promoted from one embedding."""
        hit = self._promoted(owner, lambda t: self._own_field(t, field))
        return hit if isinstance(hit, tuple) else None

    def promoted_method(self, owner: GoType, method: str) -> T | None:
        """*owner*'s method *method*, its own or promoted from one embedding.

        A field of the name at the same depth is what Go selects, so it refuses.
        So does an interface: the call dispatches to whatever implements it,
        which no declaration names, so no method spec is offered as the callee.
        """

        def lookup(t: GoType) -> Any:
            path = self._declaring_file(*t)
            if path is None or t[1] in self.facts(path).interfaces:
                return None
            found = self._method_of(t[0], t[1], method)
            if found is None and self._own_field(t, method) is not None:
                return _UNTYPED
            return found

        return self._promoted(owner, lookup)

    def _own_field(self, owner: GoType, field: str) -> Any:
        path = self._declaring_file(*owner)
        for f in self.facts(path).structs.get(owner[1], ()) if path else ():
            if f.name == field:
                resolved = None if f.written is None else self.resolve_written(path, f.written)
                return _UNTYPED if resolved is None else resolved
        return None

    def _promoted(self, owner: GoType, lookup: Callable[[GoType], Any]) -> Any:
        """Go's selector rule: the shallowest depth with a match, and one match there.

        An embedded type outside the repository, or one that is not a struct
        (an interface, whose method specs no lookup reads), may hold the member
        at its depth, so a level with one and no match stops the search there.
        """
        level, seen = [owner], {owner}
        for _ in range(_MAX_EMBED_DEPTH + 1):
            hits = [hit for t in level if (hit := lookup(t)) is not None]
            if hits:
                return hits[0] if len(hits) == 1 and hits[0] is not _UNTYPED else None
            deeper = self._embedded_in(level, seen)
            if not deeper:
                return None
            level = deeper
        return None

    def _embedded_in(self, level: list[GoType], seen: set[GoType]) -> list[GoType] | None:
        """The repository structs *level*'s structs embed, unseen yet; None when
        one of *level* is not a struct or embeds a type outside the repository."""
        # A diamond reaches one type twice at the same depth. Preserve
        # multiplicity up to two (ambiguous), without expanding every path.
        counts: dict[GoType, int] = {}
        for t in level:
            path = self._declaring_file(*t)
            fields = self.facts(path).structs.get(t[1]) if path else None
            if fields is None:
                return None
            for f in fields:
                if not f.embedded:
                    continue
                embedded = None if f.written is None else self.resolve_written(path, f.written)
                if embedded is None:
                    return None
                if embedded not in seen:
                    counts[embedded] = min(2, counts.get(embedded, 0) + 1)
        seen.update(counts)
        return [t for t, count in counts.items() for _ in range(count)]

    def _declaring_file(self, package: str, type_name: str) -> str | None:
        """The one file of *package* declaring *type_name*, or None."""
        found = [p for p in self._files_in(package) if type_name in self.facts(p).types]
        return found[0] if len(found) == 1 else None
