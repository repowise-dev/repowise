"""What a loop walks, for dialects that describe their syntax through hooks.

Go, Java, C# and Ruby share one reading of a loop header: a literal is a
constant, a fixed-width cap bounds the trip count of whatever it caps, a read
that leaves the process returns rows that grow unless it is capped or keyed
on one id, a parameter is whatever the caller passes, and a cursor walks what
its receiver was bound to. Each dialect names its own node kinds and method
names (and its binding statements); anything this reading does not settle
stays ``unknown``, which no reader takes as bounded.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, ClassVar

from .. import loop_lexicon as lex
from ..loop_facts import LoopSource
from ..table_scale import registry_source
from .base import BasePerfDialect

if TYPE_CHECKING:
    from tree_sitter import Node

    from ..loop_facts import LoopIterates, LoopMagnitude, NotBatchable, SinkProbe

    Source = tuple[LoopIterates, LoopMagnitude | None]

_UNKNOWN: Source = ("unknown", None)
_BLOCKS = frozenset({"block", "do_block"})
_SPLATS = frozenset({"splat_argument", "hash_splat_argument", "variadic_argument"})
# What a capping call's receiver may be when the cap belongs to a read.
_READS = frozenset({"unknown", "query", "caller_key", "rare_subset"})


def text_of(node: Node | None) -> str:
    return (node.text or b"").decode("utf-8", "replace") if node is not None else ""


# Names a loop's header is followed through to the reads that feed it.
_TABLE_HOPS = 3
# What a loop walks when its rows are a read's: a header that mixes a read with
# anything else (``[*rows, *helper()]``) resolves to none of these.
_READ_SOURCES = frozenset({"query", "config_table", "rare_subset"})

# The reading recurses once per link of a header's call chain; a header nested
# deeper than this (a generated chain hundreds of calls long) stays unknown.
_MAX_HEADER_DEPTH = 120


def _deeper_than(node: Node, limit: int) -> bool:
    stack = [(node, 0)]
    while stack:
        cur, depth = stack.pop()
        if depth > limit:
            return True
        stack.extend((child, depth + 1) for child in cur.children)
    return False


def _root(node: Node) -> Node:
    while node.parent is not None:
        node = node.parent
    return node


def _same_node(a: Node, b: Node) -> bool:
    return (a.id, a.start_byte, a.end_byte) == (b.id, b.start_byte, b.end_byte)


def upper_bound(cond: Node | None) -> Node | None:
    """``n`` of a counted loop's ``i < n`` / ``i <= n``; ``None`` for any other condition."""
    if cond is None or cond.type != "binary_expression":
        return None
    if not any(c.type in ("<", "<=") for c in cond.children):
        return None
    return cond.child_by_field_name("right")


@dataclass(slots=True)
class ScopeFacts:
    """One function's bindings and mutations, read in one pass over its body.

    ``bindings``: name -> ``(statement, value)`` in source order; ``changes``:
    name -> start offsets of statements that grow or step it, or hand it to a
    call that may; ``declared``: every name the function declares in any form
    (parameters, loop variables, patterns), which a file-level binding of the
    same name does not reach.
    """

    bindings: dict[bytes, list[tuple[Node, Node]]] = field(default_factory=dict)
    changes: dict[bytes, list[int]] = field(default_factory=dict)
    declared: set[bytes] = field(default_factory=set)


class IterableSources(BasePerfDialect):
    """``loop_source`` read off a dialect's loop header.

    A dialect supplies :meth:`loop_header`, :meth:`call_parts`,
    :meth:`reaching_value` and :meth:`param_names`, plus the vocabularies below.
    """

    # Function scopes a binding or parameter belongs to.
    function_kinds: frozenset[str] = frozenset()
    # Inline collection literals, integer literals and name nodes.
    literal_kinds: frozenset[str] = frozenset()
    int_kinds: frozenset[str] = frozenset()
    name_kinds: frozenset[str] = frozenset({"identifier"})
    # Wrappers read through (``(x)``, ``await x``).
    wrapper_kinds: frozenset[str] = frozenset()
    # ``recv.m()`` walks ``recv``; ``m(x)`` walks ``x``; ``m(n)`` keeps at most n.
    pass_through: frozenset[str] = frozenset()
    arg_walkers: frozenset[str] = frozenset()
    caps: frozenset[str] = frozenset()
    # ``len(xs)`` / ``xs.size()``: the size of what the counted loop walks.
    size_names: frozenset[str] = frozenset()
    # ``rows.Next()`` / ``rs.next()``: a cursor that walks its receiver.
    cursor_advances: frozenset[str] = frozenset()
    listings: frozenset[str] = frozenset()
    streams: frozenset[str] = frozenset()
    # Method names that cap a read in the query (``Limit(10)``, ``take(5)``).
    query_caps: frozenset[str] = frozenset()
    # Text that makes a listing recursive (``**``, ``AllDirectories``).
    recursive_marks: ClassVar[tuple[bytes, ...]] = (b"**",)
    recursive_listings: frozenset[str] = frozenset()
    # Property reads a listing's path may name the repository root through.
    member_kinds: frozenset[str] = frozenset()
    # Statements that step or grow the name on their left (``n++``, ``m[k] = v``),
    # and methods that grow their receiver (``xs.Add(x)``).
    change_kinds: frozenset[str] = frozenset()
    grow_methods: frozenset[str] = frozenset()
    # Nodes whose body may run zero times or one of several ways; a binding
    # under one does not surely reach code after it (its condition does).
    conditional_kinds: frozenset[str] = frozenset()
    # ``None``: a dialect whose own syntax rules size a read (Python, TS).
    read_grows: LoopMagnitude | None = "grows_with_data"
    # Call nodes of a dialect that does not read calls through :meth:`call_parts`.
    read_call_kinds: frozenset[str] = frozenset()
    # Declarations whose ``body`` holds more file-level items (a C++ namespace),
    # and class-like declarations whose members a bare name in a method may read.
    file_container_kinds: frozenset[str] = frozenset()
    member_scope_kinds: frozenset[str] = frozenset()

    # The facts of each function read in the current tree, and that tree's
    # file-level bindings; the root is held so the node ids in the keys stay live.
    _facts_cache: tuple[Node, dict[tuple[int, int, int], ScopeFacts]] | None = None
    _file_cache: tuple[Node, dict[bytes, Node | None]] | None = None

    # -- why a call stays one call per pass --------------------------------------

    def not_batchable(
        self, call: Node, loop: Node, loop_kinds: frozenset[str]
    ) -> NotBatchable | None:
        """The base reading where the dialect names its bindings. Without them,
        ``first_match`` when the loop ends with the call (``return p.find(x)``)."""
        if self.binding_fields:
            return super().not_batchable(call, loop, loop_kinds)
        if self._leaves_with(call, loop_kinds) or self.runs_once_in_loop(call, loop_kinds):
            return "first_match"
        return None

    def _leaves_with(self, call: Node, loop_kinds: frozenset[str]) -> bool:
        """*call* is part of the statement that leaves the loop."""
        cur: Node | None = call
        while cur is not None and cur.type not in self.scope_kinds | loop_kinds:
            if cur.type in self.exit_kinds:
                return self._ends_loop(cur, loop_kinds)
            cur = cur.parent
        return False

    def asks_collaborator(self, call: Node, loop: Node) -> bool:
        """Read off the element's declared type, else its name. Ceiling: only a
        header with a ``name`` or ``left`` field (Java, C#) says which it is."""
        parts = self.call_parts(call)
        element = loop.child_by_field_name("name") or loop.child_by_field_name("left")
        if parts is None or parts[1] is None or element is None:
            return False
        if element.type != "identifier" or parts[1].text != element.text:
            return False
        declared = text_of(loop.child_by_field_name("type"))
        return lex.is_collaborator(text_of(element) if declared in ("", "var") else declared)

    # -- hooks -----------------------------------------------------------------

    def loop_header(self, loop: Node) -> tuple[str, Node | None]:
        """``("each", iterable)``, ``("counted", stop)`` or ``("cursor", call)``."""
        return "each", None

    def call_parts(self, node: Node) -> tuple[str, Node | None, list[Node]] | None:
        """``(method, receiver, args)`` when *node* is a call, else ``None``."""
        return None

    def is_literal(self, node: Node) -> bool:
        """A collection the source spells out entry by entry. An empty one is
        filled later, and a splat (``[*xs]``) adds as many entries as ``xs`` holds."""
        entries = [c for c in node.named_children if c.type != "comment"]
        return (
            node.type in self.literal_kinds
            and bool(entries)
            and not any(child.type in _SPLATS for child in entries)
        )

    def member_parts(self, node: Node) -> tuple[str, Node] | None:
        """``(name, object)`` when *node* reads a property (``xs.Count``), else ``None``."""
        return None

    def bindings_of(self, node: Node) -> list[tuple[bytes, Node]]:
        """``(name, value)`` for each bare name the statement *node* binds."""
        return []

    def declared_names(self, node: Node) -> list[bytes]:
        """Names *node* declares without a value :meth:`bindings_of` reads: a
        parameter, a loop variable, a destructuring or catch pattern."""
        return []

    def escaped_names(self, node: Node) -> list[bytes]:
        """Names *node* hands to a call that may grow them (``fill(&mut xs)``)."""
        return []

    def file_bindings_of(self, item: Node) -> list[tuple[bytes, Node]]:
        """``(name, value)`` for a file-level item whose value cannot change
        (a ``const``, an enum, a read-only list)."""
        return []

    def member_names(self, owner: Node) -> set[bytes]:
        """Names a class-like *owner* declares as members or constructor parameters."""
        return set()

    def mutated_name(self, node: Node) -> bytes | None:
        """The name *node* grows or steps (``xs.Add(x)``, ``m[k] = v``, ``n++``)."""
        if node.type in self.change_kinds and node.named_children:
            return (node.named_children[0].text or b"").split(b"[", 1)[0]
        parts = self.call_parts(node) if self.grow_methods else None
        if parts is not None and parts[0] in self.grow_methods and parts[1] is not None:
            return parts[1].text
        return None

    def read_tables(self, call: Node, nodes: list[Node]) -> tuple[str, ...]:
        """The tables or ORM models the read *call* names, read off it and the
        values *nodes* its names are bound to; ``()`` when it names none."""
        return ()

    def is_cap(self, node: Node, loop: Node) -> bool:
        """*node* caps a read at a fixed count (``Limit(10)``, ``setMaxResults(5)``)."""
        parts = self.call_parts(node)
        return parts is not None and parts[0] in self.query_caps and bool(parts[2])

    def param_names(self, loop: Node) -> set[bytes]:
        """The parameters of the function *loop* sits in."""
        return set()

    def special_call(
        self,
        call: Node,
        parts: tuple[str, Node | None, list[Node]],
        loop: Node,
        probe: SinkProbe,
    ) -> Source | None:
        """A dialect's own reading of a call (``List.of(a, b)``, ``Role.values()``)."""
        return None

    def query_chain(self, node: Node) -> bool:
        """A read the sink probe does not see (an ActiveRecord relation)."""
        return False

    def fixed_slice(self, node: Node) -> Node | None:
        """The operand of a fixed-width slice (``xs[:5]``), else ``None``."""
        return None

    # -- shared reading ----------------------------------------------------------

    def loop_source(self, loop: Node, probe: SinkProbe) -> LoopSource | None:
        kind, node = self.loop_header(loop)
        if node is None or _deeper_than(node, _MAX_HEADER_DEPTH):
            return None
        if kind == "counted":
            iterates, magnitude = self._counted(node, loop, probe)
        elif kind == "cursor":
            iterates, magnitude = self._cursor(node, loop, probe)
        else:
            iterates, magnitude = self._iterable(node, loop, probe, hop=True)
        if iterates == "unknown" and magnitude is None:
            return None
        return self.with_read_tables(LoopSource(iterates, magnitude or "unknown"), node, loop, probe)

    def with_read_tables(
        self, source: LoopSource, expr: Node | None, loop: Node, probe: SinkProbe
    ) -> LoopSource:
        """*source*, with the tables its growth reads when it grows by walking a read."""
        if source.magnitude != "grows_with_data" or source.iterates not in _READ_SOURCES:
            return source
        return registry_source(replace(source, tables=self.growth_tables(expr, loop, probe)))

    def growth_tables(
        self, expr: Node | None, loop: Node, probe: SinkProbe
    ) -> tuple[str, ...] | None:
        """The tables named by the reads *expr* walks, followed through names bound
        before *loop*: ``()`` when one read names none, ``None`` with no read."""
        level = [expr] if expr is not None else []
        seen: set[bytes | None] = set()
        tables: set[str] = set()
        for _ in range(_TABLE_HOPS):
            found = self._read_level(level, loop, probe, seen, tables)
            if found is None:
                return ()
            level = found
        return tuple(sorted(tables)) or None

    def _read_level(
        self,
        level: list[Node],
        loop: Node,
        probe: SinkProbe,
        seen: set[bytes | None],
        tables: set[str],
    ) -> list[Node] | None:
        """Add the tables of the reads under *level* to *tables*, and return the
        values of the names it reads first; ``None`` when a read names no table."""
        values: list[Node] = []
        stack = list(level)
        while stack:
            node = stack.pop()
            if self._is_read(node, probe):
                named = self.read_tables(node, self._query_parts(node, loop)[0])
                if not named:
                    return None
                tables.update(named)
            elif node.type in self.name_kinds:
                if node.text not in seen:
                    seen.add(node.text)
                    values.extend(filter(None, [self.reaching_value(loop, node.text or b"")]))
            elif node.type not in _BLOCKS:
                stack.extend(node.named_children)
        return values

    def _is_read(self, node: Node, probe: SinkProbe) -> bool:
        is_call = node.type in self.read_call_kinds or self.call_parts(node) is not None
        return is_call and (probe(node) in ("db", "network") or self.query_chain(node))

    def _unwrap(self, node: Node) -> Node:
        while node.type in self.wrapper_kinds:
            inner = next((c for c in node.named_children if c.type != "comment"), None)
            if inner is None:
                break
            node = inner
        return node

    def _iterable(self, expr: Node | None, loop: Node, probe: SinkProbe, *, hop: bool) -> Source:
        if expr is None:
            return _UNKNOWN
        node = self._unwrap(expr)
        if self.is_literal(node):
            return "constant", "bounded"
        if node.type in self.int_kinds:
            return "constant", "bounded"  # Go ``range 10``
        if node.type in self.name_kinds:
            return self._name(node, loop, probe, hop=hop)
        sliced = self.fixed_slice(node)
        if sliced is not None:
            # A fixed-width slice bounds the trip count, not what is walked.
            return self._iterable(sliced, loop, probe, hop=hop)[0], "bounded"
        parts = self.call_parts(node)
        if parts is not None:
            return self._call(node, parts, loop, probe, hop=hop)
        member = self.member_parts(node)
        if member is not None and member[0] in self.pass_through:
            return self._iterable(member[1], loop, probe, hop=hop)
        if member is not None and self.query_chain(node):
            return self._query(node, loop)
        if lex.is_config_name(text_of(node)):
            return "config_table", None
        return _UNKNOWN

    def _name(self, name: Node, loop: Node, probe: SinkProbe, *, hop: bool) -> Source:
        value = self.reaching_value(loop, name.text or b"") if hop else None
        if value is not None:
            found = self._iterable(value, loop, probe, hop=False)
            if found[0] == "constant" and self._changed_before(value, loop, name.text or b""):
                found = _UNKNOWN
            if found != _UNKNOWN:
                return found
        if (name.text or b"") in self.param_names(loop):
            return "parameter", None
        if lex.is_config_name(text_of(name)):
            # A registry grows with what users register: the name alone bounds nothing.
            return "config_table", None
        return _UNKNOWN

    def _call(
        self,
        call: Node,
        parts: tuple[str, Node | None, list[Node]],
        loop: Node,
        probe: SinkProbe,
        *,
        hop: bool,
    ) -> Source:
        method, receiver, args = parts
        found = self.special_call(call, parts, loop, probe) or self._read_or_cap(
            call, parts, loop, probe, hop=hop
        )
        if found is not None:
            return found
        if method in self.pass_through and receiver is not None:
            return self._iterable(receiver, loop, probe, hop=hop)
        if method in self.arg_walkers and args:
            return self._iterable(args[0], loop, probe, hop=hop)
        if method in self.listings:
            return "listing", "grows_with_data" if self._walks_repo(call, method, loop) else None
        if method in self.streams:
            return "stream", None
        if lex.is_config_name(method, callee=True):
            return "config_table", None
        return _UNKNOWN

    def _read_or_cap(
        self,
        call: Node,
        parts: tuple[str, Node | None, list[Node]],
        loop: Node,
        probe: SinkProbe,
        *,
        hop: bool,
    ) -> Source | None:
        """A read that leaves the process, or a cap on what the loop walks.

        A cap on what is already in hand bounds the walk (``ids.first(5)``); a
        cap inside a read is the read's (``User.limit(10)``).
        """
        method, receiver, args = parts
        capped = method in self.caps and receiver is not None and self._int_arg(args)
        walked = self._iterable(receiver, loop, probe, hop=hop)[0] if capped else "unknown"
        if capped and walked not in _READS:
            return walked, "bounded"
        if probe(call) in ("db", "network") or self.query_chain(call):
            return self._query(call, loop)
        if capped and method in self.query_caps:
            return walked, None  # likely a read's own cap, which proves nothing alone
        return (walked, "bounded") if capped else None

    def _int_arg(self, args: list[Node]) -> bool:
        return len(args) == 1 and self._unwrap(args[0]).type in self.int_kinds

    def _counted(self, stop: Node, loop: Node, probe: SinkProbe, *, hop: bool = True) -> Source:
        """``i < 3`` is a constant; ``i < len(rows)`` walks ``rows``; ``i < n`` a parameter.

        A name is followed one binding deep, as in :meth:`_name`: ``val n = n``
        (Kotlin shadowing a property) would otherwise follow itself forever."""
        node = self._unwrap(stop)
        if node.type in self.int_kinds:
            return "constant", "bounded"
        if node.type in self.name_kinds:
            if (node.text or b"") in self.param_names(loop):
                return "parameter", None
            value = self.reaching_value(loop, node.text or b"") if hop else None
            if value is None or self._changed_before(value, loop, node.text or b""):
                return _UNKNOWN
            return self._counted(value, loop, probe, hop=False)
        sized = self._sized(node)
        return self._iterable(sized, loop, probe, hop=True) if sized is not None else _UNKNOWN

    def _sized(self, node: Node) -> Node | None:
        """``xs`` of ``len(xs)`` / ``xs.size()`` / ``xs.Count`` / ``xs.length``."""
        parts = self.call_parts(node)
        if parts is not None:
            method, receiver, args = parts
            if method not in self.size_names:
                return None
            if receiver is not None and not args:
                return receiver
            return args[0] if receiver is None and len(args) == 1 else None
        member = self.member_parts(node)
        return member[1] if member is not None and member[0] in self.size_names else None

    def _cursor(self, call: Node, loop: Node, probe: SinkProbe) -> Source:
        """``for rows.Next()`` / ``while (rs.next())``: the read the receiver holds."""
        parts = self.call_parts(self._unwrap(call))
        if parts is None or parts[0] not in self.cursor_advances or parts[1] is None:
            return _UNKNOWN
        return self._iterable(parts[1], loop, probe, hop=True)

    def _query(self, call: Node, loop: Node) -> Source:
        """Rows of one key, a capped read, a rare state, or rows that grow; the
        names the call reads may be bound to their statement before the loop."""
        nodes, text = self._query_parts(call, loop)
        tables = self.read_tables(call, nodes)
        if tables and all(lex.is_config_table(t) for t in tables):
            return "config_table", None
        if lex.is_key_lookup(text):
            return "caller_key", "bounded"
        # The children of one parent (``user_id = ?``) are as many as that parent
        # has, and a capped read is as large as its cap: neither settles a size.
        capped = lex.has_sql_limit(text) or any(
            self.is_cap(sub, loop) for node in nodes for sub in self._walk(node, prune=_BLOCKS)
        )
        if capped or lex.is_parent_key_filter(text):
            return "query", None
        return ("rare_subset" if lex.is_rare_filter(text) else "query"), self.read_grows

    def _query_parts(self, call: Node, loop: Node) -> tuple[list[Node], bytes]:
        """The read and the values its names are bound to, and their text."""
        # A Ruby ``find_each do ... end`` reads before its block runs.
        block = call.child_by_field_name("block")
        head = (call.text or b"")[: block.start_byte - call.start_byte] if block else call.text
        names = [n.text for n in self._walk(call, prune=_BLOCKS) if n.type in self.name_kinds]
        values = [v for name in dict.fromkeys(names) if (v := self.reaching_value(loop, name or b""))]
        text = b" ".join([head or b"", *(value.text or b"" for value in values)])
        return [call, *values], text

    def _walks_repo(self, call: Node, method: str, loop: Node) -> bool:
        """A recursive listing whose path names a repository root; any other path
        proves nothing about its size."""
        text = call.text or b""
        if method not in self.recursive_listings and not any(
            mark in text for mark in self.recursive_marks
        ):
            return False
        kinds = self.name_kinds | self.member_kinds
        names = [n for n in self._walk(call) if n.type in kinds]
        for node in [n for n in names if n.type in self.name_kinds]:
            value = self.reaching_value(loop, node.text or b"")
            if value is not None:
                names.extend(n for n in self._walk(value) if n.type in kinds)
        return any(lex.names_repo_root(text_of(n)) for n in names)

    # -- helpers the dialects share ---------------------------------------------

    def _scope(self, loop: Node) -> Node | None:
        scope = loop.parent
        while scope is not None and scope.type not in self.function_kinds:
            scope = scope.parent
        return scope

    def scope_facts(self, anchor: Node) -> ScopeFacts | None:
        """The bindings and mutations of the function around *anchor*, read once
        per function: every loop and call in it asks the same map."""
        scope = self._scope(anchor)
        return self._facts_of(scope) if scope is not None else None

    def _facts_of(self, scope: Node) -> ScopeFacts:
        key = (scope.id, scope.start_byte, scope.end_byte)
        root = _root(scope)
        cached = self._facts_cache
        if cached is None or not _same_node(cached[0], root):
            cached = self._facts_cache = (root, {})
        if key not in cached[1]:
            cached[1][key] = self._read_scope(scope)
        return cached[1][key]

    def _read_scope(self, scope: Node) -> ScopeFacts:
        facts = ScopeFacts()
        for node in self._walk(scope, prune=self.function_kinds):
            for name, value in self.bindings_of(node):
                facts.bindings.setdefault(name, []).append((node, value))
            changed = self.mutated_name(node)
            for name in ([changed] if changed else []) + self.escaped_names(node):
                facts.changes.setdefault(name, []).append(node.start_byte)
            facts.declared.update(self.declared_names(node))
        return facts

    def bindings_before(self, anchor: Node, name: bytes) -> list[tuple[Node, Node]]:
        """Every ``(statement, value)`` binding *name* that ends before *anchor*."""
        facts = self.scope_facts(anchor)
        found = facts.bindings.get(name, ()) if facts is not None else ()
        return [(stmt, value) for stmt, value in found if stmt.end_byte <= anchor.start_byte]

    def reaching_value(self, loop: Node, name: bytes) -> Node | None:
        """The value *name* surely holds at *loop*: its one binding before the
        loop, made where the loop also runs. A second binding, or one under a
        branch or loop the target loop is not in, leaves it unknown. With no
        binding before the loop, a file-level value (:meth:`file_binding`)."""
        before = self.bindings_before(loop, name)
        if not before:
            return self.file_binding(loop, name)
        if len(before) != 1 or not self._surely_reaches(before[0][0], loop):
            return None
        return before[0][1]

    def file_binding(self, loop: Node, name: bytes) -> Node | None:
        """The file-level value of *name* (:meth:`file_bindings_of`), unless a
        function or class around *loop* binds or declares the name anywhere,
        before or after the loop: that name may be the one the loop reads."""
        if type(self).file_bindings_of is IterableSources.file_bindings_of:
            return None
        node, root = loop.parent, loop
        while node is not None:
            if node.type in self.function_kinds:
                facts = self._facts_of(node)
                if name in facts.declared or name in facts.bindings:
                    return None
            elif node.type in self.member_scope_kinds and name in self.member_names(node):
                return None
            root, node = node, node.parent
        return self._file_items(root).get(name)

    def _file_items(self, root: Node) -> dict[bytes, Node | None]:
        """Every file-level binding, read once per tree; a name bound twice is ``None``."""
        cached = self._file_cache
        if cached is not None and _same_node(cached[0], root):
            return cached[1]
        items: dict[bytes, Node | None] = {}
        containers = [root]
        while containers:
            for item in containers.pop().named_children:
                body = item.child_by_field_name("body")
                if item.type in self.file_container_kinds and body is not None:
                    containers.append(body)
                for name, value in self.file_bindings_of(item):
                    items[name] = None if name in items else value
        self._file_cache = (root, items)
        return items

    def chain_root(self, node: Node) -> Node:
        """The innermost call of a method chain ``a(..).b(..).c(..)``, or a
        non-call receiver it starts from that :meth:`call_parts` reads as a call."""
        while True:
            parts = self.call_parts(node)
            receiver = self._unwrap(parts[1]) if parts is not None and parts[1] is not None else None
            if receiver is None or self.call_parts(receiver) is None:
                return node
            node = receiver

    def _surely_reaches(self, stmt: Node, loop: Node) -> bool:
        """Every node between *stmt* and the first one holding *loop* runs
        whenever that one does (a branch's condition or initializer does)."""
        prev, cur = stmt, stmt.parent
        while cur is not None and not (
            cur.start_byte <= loop.start_byte and loop.end_byte <= cur.end_byte
        ):
            if cur.type in self.conditional_kinds and prev not in (
                cur.child_by_field_name("condition"),
                cur.child_by_field_name("initializer"),
            ):
                return False
            prev, cur = cur, cur.parent
        return cur is not None

    def _changed_before(self, value: Node, loop: Node, name: bytes) -> bool:
        """*name* is grown or stepped between its binding to *value* and *loop*:
        a literal it was bound to then says nothing about its size."""
        facts = self.scope_facts(loop)
        if facts is None:
            return True
        start, end = value.end_byte, loop.start_byte
        return any(start <= at < end for at in facts.changes.get(name, ()))

    def enclosing_params(self, loop: Node, param_kinds: frozenset[str]) -> set[bytes]:
        """Names the function around *loop* takes as parameters."""
        scope = self._scope(loop)
        params = scope.child_by_field_name("parameters") if scope is not None else None
        if params is None:
            return set()
        names: set[bytes] = set()
        for node in self._walk(params):
            if node.type in param_kinds:
                name = node.child_by_field_name("name")
                if name is not None and name.text:
                    names.add(name.text)
        return names


__all__ = ["IterableSources", "ScopeFacts", "text_of", "upper_bound"]
