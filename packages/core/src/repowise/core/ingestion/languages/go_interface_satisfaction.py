"""Go structural interface satisfaction.

Background
----------
Go interfaces are satisfied *structurally*: a concrete type implements an
interface iff its method set is a superset of the interface's method set.
There is no ``implements`` keyword and no import recording the relationship,
so nothing in the import / heritage / call graph connects a concrete type to
the interfaces it satisfies. The consequence for dead-code analysis is that
an interface whose only consumers reach it through a concrete implementor
(``var w io.Writer = &File{}``; dependency-injected services; the
``return concrete`` / accept-interface-return-struct idiom) reads as an
unreferenced public export — the dominant residual ``unused_export`` bucket
for Go after call/type resolution lands (Phase 3).

This pass closes that gap the way C#/Java heritage edges do, but computed
structurally because Go has no nominal ``implements`` clause:

1. For every concrete type, collect its method set from method declarations
   (receiver type → method names), aggregated across the package's files.
2. For every interface, collect its method set from ``method_elem`` members,
   expanding embedded interfaces (``type_elem``) transitively within the repo.
3. A concrete type *satisfies* an interface when its method set ⊇ the
   interface's (non-empty) method set. Emit a ``method_implements`` edge
   ``concrete_type → interface_type``.

The edge direction (implementor → interface) lands the usage signal on the
**interface** symbol, which the dead-code analyzer reads as "something
implements this, so it is not dead" — exactly the existing treatment of
incoming ``method_implements`` edges (shared with C++/C# qualified-method
resolution). ``method_implements`` is reused rather than a plain heritage
``implements`` edge so the suppression is Go-local and needs no change to
the analyzer's edge-type tables.

The pass is **self-contained**: it parses Go source with the shared
tree-sitter grammar and emits edges. It does not depend on the resolver
context, the call resolver, or ``GoPackageIndex``. Matching is by method
*name* (signatures are not compared), so it is a deliberate over-approximation
of Go's structural rule — it can connect a type to an interface it does not
truly satisfy when names coincide. For dead-code that is the safe direction:
it suppresses *false* "dead interface" findings; it never invents a finding.
A genuinely dead interface with no name-matching implementor is still flagged.
"""

from __future__ import annotations

import posixpath
from typing import TYPE_CHECKING, Any

import structlog

from ..heritage_resolver import heritage_ancestors
from ..language_data import get_builtin_types
from ..source_text import source_bytes
from ..symbol_identity import make_symbol_id
from ..type_names import bare_type_name, type_qualifier

if TYPE_CHECKING:
    import networkx as nx
    from tree_sitter import Node

log = structlog.get_logger(__name__)

_IMPLEMENTS_CONFIDENCE = 0.6

#: ``hint_source`` on a ``method_implements`` edge whose interface's method set
#: is fully known in the repo and which the type answers method for method with
#: the same parameter and result types, between packages that import one
#: another (or one package). Override dispatch reads only these: a name-only
#: match is enough to keep an interface out of the dead-code list, not to say
#: which code a call through it runs.
GO_METHOD_SET_HINT = "go_method_set"

# Cap on embedded-interface expansion depth — guards against pathological
# embedding chains. Real Go embedding nests only a level or two. (Cycles are
# the walk's own business, not this constant's.)
_MAX_EMBED_DEPTH = 6


def _receiver_type_name(method_node: Node, src: bytes) -> str | None:
    """Return the bare receiver type of a ``method_declaration``.

    ``func (f *File) M()`` → ``File``; ``func (f File) M()`` → ``File``.
    The receiver is the first ``parameter_list`` child (the one preceding the
    method name); the declared type may be wrapped in a ``pointer_type``.
    """
    recv = None
    for child in method_node.children:
        if child.type == "parameter_list":
            recv = child
            break
    if recv is None:
        return None
    for pdecl in recv.children:
        if pdecl.type != "parameter_declaration":
            continue
        type_node = pdecl.child_by_field_name("type")
        if type_node is None:
            continue
        if type_node.type == "pointer_type":
            for c in type_node.children:
                if c.type in ("type_identifier", "generic_type"):
                    type_node = c
                    break
        if type_node.type == "generic_type":
            inner = type_node.child_by_field_name("type")
            if inner is not None:
                type_node = inner
        if type_node.type == "type_identifier":
            return src[type_node.start_byte : type_node.end_byte].decode(
                "utf-8", "ignore"
            )
    return None


Shape = tuple[tuple[str, ...], tuple[str, ...]]

# A type this pass cannot name for certain: a shape holding it certifies nothing.
_UNKNOWN = "?"

# Predeclared aliases, spelled one way.
_PREDECLARED_ALIASES = {"byte": "uint8", "rune": "int32", "any": "interface{}"}

# Predeclared Go types: written bare, they name no package's type.
_PREDECLARED = get_builtin_types("go")


class _Spelling:
    """What one file's type names denote: its own package and its imports.

    ``*Config`` written in package ``api`` and ``*api.Config`` written where
    ``api`` is imported both read ``*<api dir>.Config``; ``*template.Template``
    reads as whichever ``template`` the file imports, so ``html/template`` and
    ``text/template`` stay apart.
    """

    __slots__ = ("own", "qualifiers", "src")

    def __init__(self, src: bytes, own: str, qualifiers: dict[str, str]) -> None:
        self.src = src
        self.own = own
        self.qualifiers = qualifiers


def _spelling(src: bytes, pkg: str, parsed: Any, go_files: dict[str, Any]) -> _Spelling:
    """How the file's type names read: ``{import name: package it denotes}``.

    A dot import makes a bare name ambiguous between the file's package and
    the imported one, so the file's own names read as unknown.
    """
    out: dict[str, str] = {}
    for imp in getattr(parsed, "imports", ()) or ():
        resolved = imp.resolved_file
        target = posixpath.dirname(resolved) if resolved in go_files else imp.module_path
        for binding in imp.bindings or ():
            if binding.local_name:
                out[binding.local_name] = target
    return _Spelling(src, _UNKNOWN if "." in out else pkg, out)


def _known(shape: Shape) -> bool:
    return not any(_UNKNOWN in text for part in shape for text in part)


def _type_text(node: Node, sp: _Spelling) -> str:
    """A parameter type as every file that names the same type spells it.

    Each named type carries the package that declares it (see
    :class:`_Spelling`); space and the names inside a ``func(..)`` type go;
    ``any`` is ``interface{}``.
    """
    if node.type == "qualified_type":
        pkg = node.child_by_field_name("package")
        name = node.child_by_field_name("name")
        if pkg is None or name is None:
            return "?"
        qualifier = sp.src[pkg.start_byte : pkg.end_byte].decode("utf-8", "ignore")
        bare = sp.src[name.start_byte : name.end_byte].decode("utf-8", "ignore")
        target = sp.qualifiers.get(qualifier)
        return f"{target}.{bare}" if target else _UNKNOWN
    if node.type == "function_type":
        params = _param_types(node.child_by_field_name("parameters"), sp)
        results = _param_types(node.child_by_field_name("result"), sp)
        return f"func({','.join(params)})({','.join(results)})"
    if node.type == "interface_type" and not node.named_children:
        return "interface{}"
    if node.type == "struct_type":
        # Field names can be a package's own; ``struct{}`` has none.
        fields = any(n.type == "field_declaration" for n in _descendants(node))
        return _UNKNOWN if fields else "struct{}"
    if node.type == "array_type" and (
        # ``[N]byte``: N is a constant of the writing package.
        getattr(node.child_by_field_name("length"), "type", "") != "int_literal"
    ):
        return _UNKNOWN
    if not node.children:
        text = sp.src[node.start_byte : node.end_byte].decode("utf-8", "ignore")
        if node.type == "type_identifier" and text not in _PREDECLARED:
            return f"{sp.own}.{text}"
        return _PREDECLARED_ALIASES.get(text, text)
    return " ".join(_type_text(child, sp) for child in node.children)


def _param_types(node: Node | None, sp: _Spelling) -> tuple[str, ...]:
    """Each value's type, in order: ``(a, b int, c ...string)`` is int, int, ...string.

    A bare result type is one value and an absent result none.
    """
    if node is None:
        return ()
    if node.type != "parameter_list":
        return (_type_text(node, sp),)
    types: list[str] = []
    for decl in node.children:
        if decl.type not in ("parameter_declaration", "variadic_parameter_declaration"):
            continue
        type_node = decl.child_by_field_name("type")
        text = _type_text(type_node, sp) if type_node is not None else _UNKNOWN
        if decl.type == "variadic_parameter_declaration":
            text = "..." + text
        names = sum(1 for c in decl.children if c.type == "identifier")
        types.extend([text] * max(names, 1))
    return tuple(types)


def _shape(node: Node, sp: _Spelling) -> Shape:
    """Parameter and result types of a method declaration or method_elem."""
    return (
        _param_types(node.child_by_field_name("parameters"), sp),
        _param_types(node.child_by_field_name("result"), sp),
    )


def _generic_receiver(method_node: Node) -> bool:
    """``func (v *Box[T]) M(..)``: whether *T* fits an interface depends on the instantiation."""
    recv = method_node.child_by_field_name("receiver")
    return recv is not None and any(
        n.type == "generic_type" for n in _descendants(recv)
    )


def _descendants(node: Node):
    for child in node.children:
        yield child
        yield from _descendants(child)


class _InterfaceFacts:
    __slots__ = ("embedded", "methods", "open", "qualified_embeds", "shapes")

    def __init__(self) -> None:
        self.methods: set[str] = set()
        # Embedded interface bare names.
        self.embedded: list[str] = []
        # Method name -> parameter and result types.
        self.shapes: dict[str, Shape] = {}
        # An embed written ``pkg.Name``: its methods are not read here.
        self.qualified_embeds = False
        # A type-set element (``~int | string``): a generic constraint.
        self.open = False


def _interface_facts(iface_node: Node, src: bytes, sp: _Spelling | None = None) -> _InterfaceFacts:
    facts = _InterfaceFacts()
    for elem in iface_node.children:
        if elem.type == "method_elem":
            name_node = elem.child_by_field_name("name")
            if name_node is None:
                # Older grammars expose the name as the first field_identifier.
                name_node = next(
                    (c for c in elem.children if c.type == "field_identifier"), None
                )
            if name_node is not None:
                name = src[name_node.start_byte : name_node.end_byte].decode("utf-8", "ignore")
                facts.methods.add(name)
                if sp is not None:
                    facts.shapes[name] = _shape(elem, sp)
        elif elem.type == "type_elem":
            text = src[elem.start_byte : elem.end_byte].decode("utf-8", "ignore").strip()
            # Embedded interface: ``io.Reader`` / ``Reader``. Skip type-set
            # constraints (``~int | string``) — those are generic bounds, not
            # method-bearing embeds.
            if "|" in text or "~" in text:
                facts.open = True
                continue
            if "[" in text:
                # ``Base[int]``: its methods' types depend on the argument.
                facts.open = True
            if type_qualifier(text):
                facts.qualified_embeds = True
            bare = bare_type_name(text)
            if bare and bare[0].isalpha():
                facts.embedded.append(bare)
            else:
                facts.open = True
    return facts


class _FileFacts:
    __slots__ = ("concrete_methods", "concrete_shapes", "interfaces", "type_kind")

    def __init__(self) -> None:
        self.interfaces: dict[str, _InterfaceFacts] = {}
        # receiver type name -> method names declared in this file
        self.concrete_methods: dict[str, set[str]] = {}
        # receiver type name -> method name -> shapes its declarations write;
        # a generic receiver's methods are left out.
        self.concrete_shapes: dict[str, dict[str, set[Shape]]] = {}
        # type name -> "interface" | "concrete"
        self.type_kind: dict[str, str] = {}


def _add_type(facts: _FileFacts, node: Node, src: bytes, sp: _Spelling | None) -> None:
    """Add the type a ``type_spec`` declares."""
    name_node = node.child_by_field_name("name")
    type_node = node.child_by_field_name("type")
    if name_node is None or type_node is None:
        return
    name = src[name_node.start_byte : name_node.end_byte].decode("utf-8", "ignore")
    if type_node.type != "interface_type":
        facts.type_kind[name] = "concrete"
        return
    iface = _interface_facts(type_node, src, sp)
    if node.child_by_field_name("type_parameters") is not None:
        iface.open = True  # ``I[T]``: method types depend on T
    facts.interfaces[name] = iface
    facts.type_kind[name] = "interface"


def _add_method(facts: _FileFacts, node: Node, src: bytes, sp: _Spelling | None) -> None:
    """Add the method a ``method_declaration`` declares."""
    recv = _receiver_type_name(node, src)
    name_node = node.child_by_field_name("name")
    if recv is None or name_node is None:
        return
    mname = src[name_node.start_byte : name_node.end_byte].decode("utf-8", "ignore")
    facts.concrete_methods.setdefault(recv, set()).add(mname)
    if sp is not None:
        # A generic receiver's fit depends on the instantiation.
        shape = ((_UNKNOWN,), ()) if _generic_receiver(node) else _shape(node, sp)
        facts.concrete_shapes.setdefault(recv, {}).setdefault(mname, set()).add(shape)


def _extract_file_facts(root: Node, src: bytes, sp: _Spelling | None = None) -> _FileFacts:
    """The file's package-level types and its methods.

    A type declared inside a function body is that function's own and is left
    out: it would otherwise merge with a package-level type of the same name.
    """
    facts = _FileFacts()
    # A long expression nests deeper than Python calls may.
    pending = [root]
    while pending:
        node = pending.pop()
        if node.type == "block":
            continue
        if node.type == "type_spec":
            _add_type(facts, node, src, sp)
        elif node.type == "method_declaration":
            _add_method(facts, node, src, sp)
        pending.extend(reversed(node.children))
    return facts


def _parse_go(src: bytes) -> Node | None:
    """Parse Go source into a tree-sitter root node using the shared grammar."""
    from ..parser import _get_language  # local import: avoid cycle at module load

    try:
        from tree_sitter import Parser
    except Exception:  # pragma: no cover - tree_sitter always present in practice
        return None
    lang = _get_language("go")
    if lang is None:
        return None
    return Parser(lang).parse(src).root_node


def go_embedded_interfaces(type_source: str) -> list[tuple[str | None, str]]:
    """``(package qualifier, name)`` of each interface embedded in *type_source*.

    *type_source* is the text of one ``type X interface { ... }`` declaration.
    ``io.RuneReader`` yields ``("io", "RuneReader")`` and ``Base`` yields
    ``(None, "Base")``. Type-set constraints (``~int | string``) are skipped, as
    in ``_interface_facts``: they are generic bounds, not method-bearing embeds.
    """
    root = _parse_go(b"package p\n" + type_source.encode("utf-8"))
    if root is None:
        return []
    src = b"package p\n" + type_source.encode("utf-8")
    found: list[tuple[str | None, str]] = []

    def first_interface(node: Node) -> Node | None:
        if node.type == "interface_type":
            return node
        for child in node.children:
            hit = first_interface(child)
            if hit is not None:
                return hit
        return None

    iface = first_interface(root)
    if iface is None:
        return found
    for elem in iface.children:
        if elem.type != "type_elem":
            continue
        text = src[elem.start_byte : elem.end_byte].decode("utf-8", "ignore").strip()
        if "|" in text or "~" in text or "[" in text:
            continue
        qualifier = type_qualifier(text) or None
        name = bare_type_name(text)
        if name and name[0].isalpha():
            found.append((qualifier, name))
    return found


# GOOS and GOARCH values a file name can end in (``x_linux.go``, ``x_arm64.go``).
_GOOS = frozenset(
    {
        "aix", "android", "darwin", "dragonfly", "freebsd", "hurd", "illumos", "ios", "js",
        "linux", "nacl", "netbsd", "openbsd", "plan9", "solaris", "wasip1", "windows", "zos",
    }
)
_GOARCH = frozenset(
    {
        "386", "amd64", "arm", "arm64", "loong64", "mips", "mips64", "mips64le", "mipsle",
        "ppc64", "ppc64le", "riscv64", "s390x", "wasm",
    }
)
_BUILD_PREFIXES = ("//go:build", "// +build", "//+build")


def _build_tag(root: Node, src: bytes, path: str) -> str | None:
    """The file's build constraint as written, or None when every build has it."""
    for child in root.children:
        if child.type == "package_clause":
            break
        if child.type == "comment":
            text = src[child.start_byte : child.end_byte].decode("utf-8", "ignore").strip()
            if text.startswith(_BUILD_PREFIXES):
                return text.split(None, 1)[1].strip() if " " in text else text
    parts = posixpath.basename(path).removesuffix(".go").removesuffix("_test").split("_")
    suffix = [p for p in parts[1:][-2:] if p in _GOOS or p in _GOARCH]
    return "_".join(suffix) or None


def _one_build(tags: dict[str, set[str | None]], shapes: dict[str, Shape]) -> bool:
    """Whether one build holds a declaration of every required method.

    A method some file declares with no constraint is in every build; the
    rest must share a constraint, compared as written (``x_linux.go`` and
    ``//go:build linux`` read as the same). A ``linux`` file declaring ``M``
    and a ``windows`` one declaring ``N`` never meet.
    """
    common: set[str | None] | None = None
    for name in shapes:
        found = tags.get(name, set())
        if None in found:
            continue
        common = set(found) if common is None else common & found
        if not common:
            return False
    return True


def _spelled_out(
    key: tuple[str, str],
    interface_methods: dict[tuple[str, str], set[str]],
    interface_embeds: dict[tuple[str, str], list[str]],
    interface_shapes: dict[tuple[str, str], dict[str, Shape]],
    unknown_methods: set[tuple[str, str]],
) -> dict[str, Shape] | None:
    """Every method's shape of interface *key*, embeds included, or None.

    None unless every interface it embeds, to any depth, is of its package,
    is declared by the repo, and is itself known.
    """
    shapes: dict[str, Shape] = {}
    seen: set[tuple[str, str]] = set()
    stack = [key]
    while stack:
        found = stack.pop()
        if found in seen:
            continue
        seen.add(found)
        if found in unknown_methods or found not in interface_methods:
            return None
        shapes.update(interface_shapes.get(found, {}))
        stack.extend((key[0], bare) for bare in interface_embeds.get(found, ()))
    return shapes


def _package_imports(graph: nx.DiGraph, go_files: dict[str, Any]) -> set[tuple[str, str]]:
    """``(importer dir, imported dir)`` for every Go package that imports another."""
    imports: set[tuple[str, str]] = set()
    for path in go_files:
        if not graph.has_node(path):
            continue
        here = posixpath.dirname(path)
        for _, target, data in graph.out_edges(path, data=True):
            if data.get("edge_type") != "imports" or target not in go_files:
                continue
            there = posixpath.dirname(target)
            if there != here:
                imports.add((here, there))
    return imports


def _reaches(
    ikey: tuple[str, str],
    ckey: tuple[str, str],
    iface_file: str,
    shapes: dict[str, Shape],
    imports: set[tuple[str, str]],
    *,
    same_package: bool,
) -> bool:
    """Whether a value of type *ckey* can reach interface *ikey*: ``(package dir, name)``.

    Code that sees both is nearly always one package importing the other. An
    unexported interface is named only inside its package, so that package
    must import the type's; one declared in a ``_test.go`` file is seen only
    by its own package's tests. An unexported method name is its package's
    own, so no type of another package declares it. One method (``Close()
    error``, ``String() string``) is met by chance by types that never reach
    the interface: across packages it takes two to show the type was written
    to it.
    """
    (ipkg, iface), cpkg = ikey, ckey[0]
    if same_package:
        return True
    if (
        iface_file.endswith("_test.go")
        or len(shapes) < 2
        or not all(name[:1].isupper() for name in shapes)
    ):
        return False
    if cpkg == ipkg:
        # ``package p_test`` beside ``p``: it imports p, and p never sees it.
        return iface[:1].isupper()
    if not iface[:1].isupper():
        return (ipkg, cpkg) in imports
    return (ipkg, cpkg) in imports or (cpkg, ipkg) in imports


def resolve_go_interface_satisfaction(
    graph: nx.DiGraph, parsed_files: dict[str, Any], source_map: dict[str, bytes] | None = None
) -> int:
    """Emit ``method_implements`` edges for structural Go interface satisfaction.

    A file is read from *source_map*, or from disk when the map lacks it.
    Returns the number of edges added.
    """
    go_files = {
        path: parsed
        for path, parsed in parsed_files.items()
        if parsed.file_info.language == "go"
    }
    if not go_files:
        return 0

    # --- Pass 1: collect per-file facts -----------------------------------
    # Per package directory: type name -> defining file, and method sets.
    # Go's package is a directory, so methods of a type may be spread across
    # sibling files; aggregate by (pkg_dir, type_name).
    type_def_file: dict[tuple[str, str], str] = {}
    concrete_methods: dict[tuple[str, str], set[str]] = {}
    interface_methods: dict[tuple[str, str], set[str]] = {}
    interface_embeds: dict[tuple[str, str], list[str]] = {}
    # For the strict relation override dispatch reads (``GO_METHOD_SET_HINT``).
    # Concrete shapes are keyed by (dir, type, whether the files are tests):
    # ``package p_test`` shares p's directory, and a method a test file
    # declares is not counted for a type the package declares, nor the
    # reverse, the same split ``dispatch_edges`` makes.
    concrete_shapes: dict[tuple[str, str, bool], dict[str, set[Shape]]] = {}
    interface_shapes: dict[tuple[str, str], dict[str, Shape]] = {}
    interface_seen: dict[tuple[str, str], tuple] = {}
    unknown_methods: set[tuple[str, str]] = set()
    # Build constraint of each file declaring a method (None: every build).
    method_tags: dict[tuple[str, str, bool], dict[str, set[str | None]]] = {}
    kinds_seen: dict[tuple[str, str], set[str]] = {}
    clause: dict[str, str | None] = {}

    for path, parsed in go_files.items():
        data = source_bytes(path, parsed.file_info.abs_path, source_map)
        root = _parse_go(data)
        if root is None:
            continue
        pkg = posixpath.dirname(path)
        facts = _extract_file_facts(root, data, _spelling(data, pkg, parsed, go_files))
        is_test = path.endswith("_test.go")
        tag = _build_tag(root, data, path)
        clause[path] = getattr(parsed, "module_name", None)

        for tname, kind in facts.type_kind.items():
            type_def_file[(pkg, tname)] = path
            kinds_seen.setdefault((pkg, tname), set()).add(kind)
            if kind == "interface":
                iface = facts.interfaces[tname]
                interface_methods.setdefault((pkg, tname), set()).update(iface.methods)
                interface_embeds.setdefault((pkg, tname), []).extend(iface.embedded)
                interface_shapes.setdefault((pkg, tname), {}).update(iface.shapes)
                # Declared in two files (build variants, or ``p`` and
                # ``p_test``) that disagree: which set a caller sees is not known.
                spelled = (sorted(iface.shapes.items()), sorted(iface.embedded))
                if interface_seen.setdefault((pkg, tname), spelled) != spelled:
                    unknown_methods.add((pkg, tname))
                if iface.open or iface.qualified_embeds:
                    unknown_methods.add((pkg, tname))
        for recv, mnames in facts.concrete_methods.items():
            concrete_methods.setdefault((pkg, recv), set()).update(mnames)
        for recv, shapes in facts.concrete_shapes.items():
            held = concrete_shapes.setdefault((pkg, recv, is_test), {})
            tags = method_tags.setdefault((pkg, recv, is_test), {})
            for mname, found in shapes.items():
                held.setdefault(mname, set()).update(found)
                tags.setdefault(mname, set()).add(tag)

    if not interface_methods:
        return 0

    # --- Pass 2: expand embedded interfaces (transitive, within repo) ------
    # Resolve an embedded bare name to an interface in the same package first,
    # then any package. External embeds (io.Reader) stay unresolved — their
    # methods are simply absent from the set, which only makes matching more
    # conservative (a concrete type still needs the explicit methods).
    name_to_iface_keys: dict[str, list[tuple[str, str]]] = {}
    for key in interface_methods:
        name_to_iface_keys.setdefault(key[1], []).append(key)

    def _embedded(key: tuple[str, str]) -> list[tuple[str, str]]:
        """The interfaces *key* embeds, resolved to keys of their own."""
        pkg = key[0]
        out: list[tuple[str, str]] = []
        for bare in interface_embeds.get(key, ()):
            # Prefer an embedded interface in the same package; otherwise take
            # the name only when the repo holds exactly one interface with it.
            if (pkg, bare) in interface_methods:
                out.append((pkg, bare))
                continue
            candidates = name_to_iface_keys.get(bare)
            if candidates and len(candidates) == 1:
                out.append(candidates[0])
        return out

    # Anchor is (package dir, name), so same-named interfaces in different
    # packages stay separate.
    expanded_iface: dict[tuple[str, str], frozenset[str]] = {}
    # The interfaces whose whole method set the repo spells out, with each
    # method's shape: every embed is an unqualified interface of the same
    # package whose own set is known, to any depth. ``io.Reader``, ``any``,
    # ``comparable``, a type set, or a ``pkg.Name`` embed leave it out.
    # Deliberate ceiling: a ``pkg.Name`` embed of a repo interface could be
    # followed through the file's imports; it is refused instead.
    known_shapes: dict[tuple[str, str], dict[str, Shape]] = {}
    for key in interface_methods:
        methods: set[str] = set()
        reached_keys = list(heritage_ancestors(key, _embedded, max_expand_depth=_MAX_EMBED_DEPTH))
        for reached in reached_keys:
            methods |= interface_methods.get(reached, set())
        shapes = _spelled_out(key, interface_methods, interface_embeds, interface_shapes, unknown_methods)
        if methods:
            expanded_iface[key] = frozenset(methods)
            if shapes:
                known_shapes[key] = shapes

    imports = _package_imports(graph, go_files)

    # --- Pass 3: index concrete types by method name, then match ----------
    method_to_concrete: dict[str, list[tuple[str, str]]] = {}
    for ckey, mnames in concrete_methods.items():
        for m in mnames:
            method_to_concrete.setdefault(m, []).append(ckey)

    count = 0
    for ikey, imethods in expanded_iface.items():
        iface_file = type_def_file.get(ikey)
        if iface_file is None:
            continue
        iface_id = make_symbol_id(iface_file, ikey[1])
        if not graph.has_node(iface_id):
            continue
        # Candidate concrete types = those declaring the interface's rarest
        # method; verify the full superset relation against each.
        rarest = min(imethods, key=lambda m: len(method_to_concrete.get(m, ())))
        candidates = method_to_concrete.get(rarest, ())
        for ckey in candidates:
            if ckey == ikey:
                continue
            if not imethods <= concrete_methods.get(ckey, set()):
                continue
            concrete_file = type_def_file.get(ckey)
            if concrete_file is None:
                continue
            concrete_id = make_symbol_id(concrete_file, ckey[1])
            if concrete_id == iface_id or not graph.has_node(concrete_id):
                continue
            if graph.has_edge(concrete_id, iface_id):
                continue
            attrs: dict[str, Any] = {}
            shapes = known_shapes.get(ikey)
            side = (*ckey, concrete_file.endswith("_test.go"))
            declared = concrete_shapes.get(side, {})
            if (
                shapes is not None
                # A name declared as an interface in one file and a type in
                # another (build variants) is neither for certain.
                and len(kinds_seen.get(ikey, ())) == 1
                and len(kinds_seen.get(ckey, ())) == 1
                and _reaches(
                    ikey, ckey, iface_file, shapes, imports,
                    same_package=ckey[0] == ikey[0] and clause.get(concrete_file) == clause.get(iface_file),
                )
                # Every declaration of each method: dispatch links them all,
                # so build variants that disagree certify none of them.
                and all(
                    _known(shape) and declared.get(name) == {shape} for name, shape in shapes.items()
                )
                and _one_build(method_tags.get(side, {}), shapes)
            ):
                attrs["hint_source"] = GO_METHOD_SET_HINT
            graph.add_edge(
                concrete_id,
                iface_id,
                edge_type="method_implements",
                confidence=_IMPLEMENTS_CONFIDENCE,
                imported_names=[],
                **attrs,
            )
            count += 1

    return count
