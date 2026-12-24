"""Luau AST helpers: module return-table exports, out-of-line table methods, visibility and signatures."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field

from tree_sitter import Node

from ..extractors.helpers import node_text

#: Modifier recorded on anonymous returned-table ``field`` functions so they are
#: published on the module without entering the file's lexical bare-name scope.
LUAU_TABLE_FIELD = "table_field"

_ALL_CAPS_CONST_RE = re.compile(r"^[A-Z][A-Z0-9_]+$")

_INSTANCE_LOOKUP_METHODS = frozenset(
    {
        "GetService",
        "FindService",
        "WaitForChild",
        "FindFirstChild",
        "FindFirstChildOfClass",
        "FindFirstChildWhichIsA",
        "FindFirstAncestor",
        "FindFirstAncestorOfClass",
        "FindFirstAncestorWhichIsA",
    }
)

_METAMETHOD_NAMES = frozenset(
    {
        "__index",
        "__newindex",
        "__call",
        "__concat",
        "__unm",
        "__add",
        "__sub",
        "__mul",
        "__div",
        "__idiv",
        "__mod",
        "__pow",
        "__tostring",
        "__metatable",
        "__eq",
        "__lt",
        "__le",
        "__mode",
        "__len",
        "__iter",
    }
)

_ATTRIBUTE_TOKEN_RE = re.compile(
    rb"@\[(?P<bracket>(?:[^\[\]\"']|\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*')*)\]"
    rb"|@(?P<bare>[A-Za-z_]\w*)"
)

_TABLE_WRAPPERS = frozenset({"table.freeze", "setmetatable"})
_INDEX_EXPRS = frozenset({"dot_index_expression", "method_index_expression"})
_CAST_OR_PAREN = frozenset({"cast_expression", "parenthesized_expression"})
_GROUP_DELTA: dict[int, int] = {
    ord("{"): 1,
    ord("("): 1,
    ord("["): 1,
    ord("}"): -1,
    ord(")"): -1,
    ord("]"): -1,
}


@dataclass(frozen=True)
class LuauFileExports:
    """Module-level table and ``return`` surface of one Luau file."""

    container_tables: frozenset[str] = field(default_factory=frozenset)
    returned_tables: frozenset[str] = field(default_factory=frozenset)
    returned_members: frozenset[str] = field(default_factory=frozenset)
    local_bindings: frozenset[str] = field(default_factory=frozenset)


@dataclass
class _ExportAccumulator:
    src: str
    local_bindings: set[str] = field(default_factory=set)
    table_vars: set[str] = field(default_factory=set)
    container_tables: set[str] = field(default_factory=set)
    returned_tables: set[str] = field(default_factory=set)
    returned_members: set[str] = field(default_factory=set)


_EMPTY_EXPORTS = LuauFileExports()


def _node_type(node: Node | None) -> str:
    return "" if node is None else node.type


def _stripped_text(node: Node | None, src: str) -> str | None:
    if node is None:
        return None
    return node_text(node, src).strip() or None


def _child_of_type(node: Node | None, kind: str) -> Node | None:
    if node is None:
        return None
    return next((c for c in node.named_children if c.type == kind), None)


def _first_named(node: Node | None) -> Node | None:
    if node is None or not node.named_children:
        return None
    return node.named_children[0]


def _has_token(node: Node, token_type: str) -> bool:
    return any(child.type == token_type for child in node.children)


def _unwrap_expr(node: Node | None) -> Node | None:
    """Peel Luau casts and parentheses around an expression."""
    cur = node
    while cur is not None and cur.type in _CAST_OR_PAREN:
        cur = _first_named(cur)
    return cur


def _call_callee_name(call: Node, src: str) -> str:
    callee = call.child_by_field_name("name")
    return node_text(callee, src).strip() if callee is not None else ""


def _unwrap_wrapper_call(call: Node, src: str) -> Node | None:
    first_arg = _first_named(call.child_by_field_name("arguments"))
    if first_arg is None or _call_callee_name(call, src) not in _TABLE_WRAPPERS:
        return None
    return _unwrap_expr(first_arg)


def _unwrap_table_wrapper(node: Node | None, src: str) -> Node | None:
    """Peel ``table.freeze(x)`` and ``setmetatable(x, ...)`` around an expression."""
    cur = _unwrap_expr(node)
    while cur is not None and cur.type == "function_call":
        inner = _unwrap_wrapper_call(cur, src)
        if inner is None:
            break
        cur = inner
    return cur


def _peel_index_chain(node: Node | None) -> Node | None:
    cur = node
    while cur is not None and cur.type in _INDEX_EXPRS:
        cur = cur.child_by_field_name("table")
    return cur


def _ident_name(node: Node | None, src: str) -> str | None:
    if node is None or node.type != "identifier":
        return None
    return node_text(node, src).strip() or None


def _root_table_name(node: Node | None, src: str) -> str | None:
    """Leftmost identifier of a ``dot_index_expression`` / ``method_index_expression`` chain."""
    return _ident_name(_peel_index_chain(node), src)


def _field_is_callable(child: Node) -> bool:
    if child.type != "field":
        return False
    val = _unwrap_expr(child.child_by_field_name("value"))
    return val is not None and val.type == "function_definition"


def _table_has_callable_field(table_node: Node) -> bool:
    return any(_field_is_callable(child) for child in table_node.named_children)


def _is_setmetatable_call(cur: Node | None, src: str) -> bool:
    if _node_type(cur) != "function_call":
        return False
    return cur is not None and _call_callee_name(cur, src) == "setmetatable"


def _mark_metatable_arg(arg: Node, acc: _ExportAccumulator) -> None:
    aname = _ident_name(_unwrap_expr(arg), acc.src)
    if aname and aname in acc.table_vars:
        acc.container_tables.add(aname)


def _named_call_args(call: Node) -> list[Node]:
    args = call.child_by_field_name("arguments")
    return args.named_children if args is not None else []


def _record_setmetatable_args(call: Node | None, acc: _ExportAccumulator) -> bool:
    cur = _unwrap_expr(call)
    if cur is None or not _is_setmetatable_call(cur, acc.src):
        return False
    for arg in _named_call_args(cur):
        _mark_metatable_arg(arg, acc)
    return True


def _as_table_ctor(node: Node | None) -> Node | None:
    return node if _node_type(node) == "table_constructor" else None


def _record_table_binding(name: str, rhs: Node | None, acc: _ExportAccumulator) -> None:
    has_mt = _record_setmetatable_args(rhs, acc)
    ctor = _as_table_ctor(_unwrap_table_wrapper(rhs, acc.src))
    if ctor is None:
        return
    acc.table_vars.add(name)
    if has_mt or _table_has_callable_field(ctor):
        acc.container_tables.add(name)


def _declared_var_names(var_list: Node | None, src: str) -> list[str]:
    if var_list is None:
        return []
    names = (_ident_name(ident, src) for ident in var_list.children_by_field_name("name"))
    return [n for n in names if n]


def _rhs_of_assignment(assign: Node | None) -> Node | None:
    return _unwrap_expr(_first_named(_child_of_type(assign, "expression_list")))


def _scan_local_decl(stmt: Node, acc: _ExportAccumulator) -> None:
    assign = _child_of_type(stmt, "assignment_statement")
    vlist = _child_of_type(assign or stmt, "variable_list")
    names = _declared_var_names(vlist, acc.src)
    acc.local_bindings.update(names)
    if assign is not None and len(names) == 1:
        _record_table_binding(names[0], _rhs_of_assignment(assign), acc)


def _is_index_or_fn_assign(lhs: Node, rhs: Node | None, src: str) -> bool:
    field_node = lhs.child_by_field_name("field")
    if field_node is not None and node_text(field_node, src).strip() == "__index":
        return True
    return rhs is not None and rhs.type == "function_definition"


def _record_member_container(node: Node, acc: _ExportAccumulator) -> None:
    root_name = _root_table_name(node, acc.src)
    if root_name:
        acc.container_tables.add(root_name)


def _is_member_assign(lhs: Node, rhs: Node | None, src: str) -> bool:
    return lhs.type == "dot_index_expression" and _is_index_or_fn_assign(lhs, rhs, src)


def _scan_assignment(stmt: Node, acc: _ExportAccumulator) -> None:
    lhs = _first_named(_child_of_type(stmt, "variable_list"))
    if lhs is None:
        return
    rhs = _rhs_of_assignment(stmt)
    if lhs.type == "identifier":
        _record_table_binding(node_text(lhs, acc.src).strip(), rhs, acc)
    elif _is_member_assign(lhs, rhs, acc.src):
        _record_member_container(lhs, acc)


def _scan_function_decl(stmt: Node, acc: _ExportAccumulator) -> None:
    name_node = stmt.child_by_field_name("name")
    if name_node is None:
        return
    if _has_token(stmt, "local"):
        acc.local_bindings.add(node_text(name_node, acc.src).strip())
    elif name_node.type in _INDEX_EXPRS:
        _record_member_container(name_node, acc)


def _scan_call_stmt(stmt: Node, acc: _ExportAccumulator) -> None:
    _record_setmetatable_args(stmt, acc)


def _record_returned_field(child: Node, acc: _ExportAccumulator) -> None:
    if child.type != "field":
        return
    fval_name = _ident_name(_unwrap_expr(child.child_by_field_name("value")), acc.src)
    if fval_name:
        acc.returned_members.add(fval_name)


def _record_returned_fields(table_node: Node, acc: _ExportAccumulator) -> None:
    for child in table_node.named_children:
        _record_returned_field(child, acc)


def _scan_return_stmt(stmt: Node, acc: _ExportAccumulator) -> None:
    first_expr = _first_named(_child_of_type(stmt, "expression_list"))
    _record_setmetatable_args(first_expr, acc)
    val = _unwrap_table_wrapper(first_expr, acc.src)
    if val is None:
        return
    ident = _ident_name(val, acc.src)
    if ident:
        acc.returned_tables.add(ident)
    elif val.type == "table_constructor":
        _record_returned_fields(val, acc)


_STMT_SCANNERS: dict[str, Callable[[Node, _ExportAccumulator], None]] = {
    "variable_declaration": _scan_local_decl,
    "assignment_statement": _scan_assignment,
    "function_declaration": _scan_function_decl,
    "function_call": _scan_call_stmt,
    "return_statement": _scan_return_stmt,
}


def _root_node(node: Node) -> Node:
    while node.parent is not None:
        node = node.parent
    return node


def _first_match_root(matches: list[dict]) -> Node | None:
    for capture in matches:
        hit = next((nodes[0] for nodes in capture.values() if nodes), None)
        if hit is not None:
            return _root_node(hit)
    return None


def collect_luau_file_exports(matches: list[dict], src: str) -> LuauFileExports:
    """Inspect the file's top-level ``chunk`` once to classify tables and exports."""
    root = _first_match_root(matches)
    if root is None:
        return _EMPTY_EXPORTS
    acc = _ExportAccumulator(src=src)
    for stmt in root.named_children:
        scanner = _STMT_SCANNERS.get(stmt.type)
        if scanner is not None:
            scanner(stmt, acc)
    return LuauFileExports(
        container_tables=frozenset(acc.container_tables),
        returned_tables=frozenset(acc.returned_tables),
        returned_members=frozenset(acc.returned_members),
        local_bindings=frozenset(acc.local_bindings),
    )


def _climb_parens(node: Node) -> Node:
    cur = node
    while _node_type(cur.parent) == "parenthesized_expression" and cur.parent is not None:
        cur = cur.parent
    return cur


def _is_luau_iife(fn_node: Node) -> bool:
    cur = _climb_parens(fn_node)
    parent = cur.parent
    if _node_type(parent) != "function_call" or parent is None:
        return False
    return parent.child_by_field_name("name") == cur


def _blocks_load_time(ancestor: Node) -> bool:
    if ancestor.type == "function_declaration":
        return True
    return ancestor.type == "function_definition" and not _is_luau_iife(ancestor)


def luau_assignment_runs_at_load(node: Node) -> bool:
    """True when *node* executes at module load rather than inside a callable body."""
    ancestor = node.parent
    while ancestor is not None:
        if _blocks_load_time(ancestor):
            return False
        ancestor = ancestor.parent
    return True


def _is_first_arg(cur: Node, parent: Node) -> bool:
    return parent.type == "arguments" and _first_named(parent) == cur


def _is_wrapper_call(call: Node | None, src: str) -> bool:
    if _node_type(call) != "function_call" or call is None:
        return False
    return _call_callee_name(call, src) in _TABLE_WRAPPERS


def _wrapper_call_parent(cur: Node, parent: Node, src: str) -> Node | None:
    if not _is_first_arg(cur, parent):
        return None
    return parent.parent if _is_wrapper_call(parent.parent, src) else None


def _is_table_wrapper_parent(cur: Node, parent: Node, src: str) -> Node | None:
    if parent.type in _CAST_OR_PAREN:
        return parent
    return _wrapper_call_parent(cur, parent, src)


def _climb_table_wrappers(table_node: Node, src: str) -> Node:
    cur = table_node
    while cur.parent is not None:
        stepped = _is_table_wrapper_parent(cur, cur.parent, src)
        if stepped is None:
            break
        cur = stepped
    return cur


def _is_top_level_assign_parent(outer: Node | None) -> bool:
    otype = _node_type(outer)
    if otype == "chunk":
        return True
    if otype != "variable_declaration" or outer is None:
        return False
    return _node_type(outer.parent) == "chunk"


def _owner_from_assign_stmt(stmt: Node, src: str) -> tuple[bool, str | None]:
    if not _is_top_level_assign_parent(stmt.parent):
        return False, None
    names = _declared_var_names(_child_of_type(stmt, "variable_list"), src)
    return (True, names[0]) if len(names) == 1 else (False, None)


def _enclosing_expr_stmt(table_node: Node, src: str) -> Node | None:
    holder = _climb_table_wrappers(table_node, src).parent
    if _node_type(holder) != "expression_list" or holder is None:
        return None
    return holder.parent


def _table_constructor_owner(table_node: Node, src: str) -> tuple[bool, str | None]:
    """``(keep, owner_name)`` for a ``table_constructor`` holding a function field."""
    stmt = _enclosing_expr_stmt(table_node, src)
    if stmt is None:
        return False, None
    if stmt.type == "return_statement":
        return _node_type(stmt.parent) == "chunk", None
    if stmt.type == "assignment_statement":
        return _owner_from_assign_stmt(stmt, src)
    return False, None


def _fn_decl_parent(def_node: Node, src: str) -> str | None:
    fn_name = def_node.child_by_field_name("name")
    if fn_name is None or fn_name.type not in _INDEX_EXPRS:
        return None
    return _stripped_text(fn_name.child_by_field_name("table"), src)


def _assign_parent(name_nodes: list[Node], src: str) -> str | None:
    parent = name_nodes[0].parent if name_nodes else None
    if _node_type(parent) != "dot_index_expression" or parent is None:
        return None
    return _stripped_text(parent.child_by_field_name("table"), src)


def _field_parent(def_node: Node, src: str) -> str | None:
    if def_node.parent is None or def_node.parent.type != "table_constructor":
        return None
    keep, owner = _table_constructor_owner(def_node.parent, src)
    return owner if keep else None


def luau_parent_name(def_node: Node, name_nodes: list[Node], src: str) -> str | None:
    """Return the owning table/class name for a Luau method or table-scoped function."""
    ntype = def_node.type
    if ntype == "function_declaration":
        return _fn_decl_parent(def_node, src)
    if ntype == "assignment_statement":
        return _assign_parent(name_nodes, src)
    return _field_parent(def_node, src) if ntype == "field" else None


def _is_pcall_require(call: Node, src: str) -> bool:
    first_arg = _first_named(call.child_by_field_name("arguments"))
    return first_arg is not None and node_text(first_arg, src).strip() == "require"


def _is_lookup_method_callee(callee: Node, src: str) -> bool:
    member = callee.child_by_field_name("method") or callee.child_by_field_name("field")
    return member is not None and node_text(member, src).strip() in _INSTANCE_LOOKUP_METHODS


def _is_direct_or_pcall_require(cname: str | None, call: Node, src: str) -> bool:
    if cname == "require":
        return True
    return cname in ("pcall", "xpcall") and _is_pcall_require(call, src)


def _is_require_or_lookup_call(call: Node, src: str) -> bool:
    callee = call.child_by_field_name("name")
    if callee is None:
        return False
    if callee.type in _INDEX_EXPRS:
        return _is_lookup_method_callee(callee, src)
    return _is_direct_or_pcall_require(_ident_name(callee, src), call, src)


def _peel_table_accesses(expr: Node | None) -> Node | None:
    cur = _unwrap_expr(expr)
    while cur is not None and cur.type in ("dot_index_expression", "bracket_index_expression"):
        cur = _unwrap_expr(cur.child_by_field_name("table"))
    return cur


def _is_module_or_instance_ref(expr: Node | None, src: str) -> bool:
    """True when *expr* binds a ``require(...)``, ``GetService(...)``, or ``script``/``game`` path."""
    cur = _peel_table_accesses(expr)
    if cur is None:
        return False
    if cur.type == "identifier":
        return node_text(cur, src).strip() in ("script", "game", "workspace")
    return _is_require_or_lookup_call(cur, src) if cur.type == "function_call" else False


def _table_or_const_kind(name: str, exports: LuauFileExports) -> str | None:
    if name in exports.container_tables:
        return "class"
    if _ALL_CAPS_CONST_RE.fullmatch(name):
        return "constant"
    return "variable" if name in exports.returned_tables else None


def _var_decl_kind(def_node: Node, name: str, exports: LuauFileExports, src: str) -> str | None:
    assign = _child_of_type(def_node, "assignment_statement")
    if len(_declared_var_names(_child_of_type(assign, "variable_list"), src)) != 1:
        return None
    rhs = _rhs_of_assignment(assign)
    if _node_type(rhs) == "function_definition":
        return "function"
    return None if _is_module_or_instance_ref(rhs, src) else _table_or_const_kind(name, exports)


def _assign_stmt_kind(def_node: Node, name: str, exports: LuauFileExports, _src: str) -> str | None:
    if not luau_assignment_runs_at_load(def_node):
        return None
    lhs = _first_named(_child_of_type(def_node, "variable_list"))
    if lhs is not None and lhs.type == "identifier":
        return _table_or_const_kind(name, exports)
    return "function"


def _field_kind(def_node: Node, _name: str, _exports: LuauFileExports, src: str) -> str | None:
    tbl_ctor = def_node.parent
    if tbl_ctor is None or tbl_ctor.type != "table_constructor":
        return None
    keep, _ = _table_constructor_owner(tbl_ctor, src)
    return "function" if keep else None


_KIND_DISPATCH: dict[str, Callable[[Node, str, LuauFileExports, str], str | None]] = {
    "variable_declaration": _var_decl_kind,
    "assignment_statement": _assign_stmt_kind,
    "field": _field_kind,
}


def luau_symbol_kind(
    def_node: Node,
    name: str,
    exports: LuauFileExports,
    src: str,
) -> str | None:
    """Determine the real ``SymbolKind`` of a Luau match, or ``None`` to drop it."""
    handler = _KIND_DISPATCH.get(def_node.type)
    return handler(def_node, name, exports, src) if handler is not None else None


def _member_is_public_name(name: str) -> bool:
    return name in _METAMETHOD_NAMES or not name.startswith("_")


def _def_target_expr(def_node: Node) -> Node | None:
    if def_node.type == "function_declaration":
        return def_node.child_by_field_name("name")
    if def_node.type == "assignment_statement":
        return _first_named(_child_of_type(def_node, "variable_list"))
    return None


def _raw_ident_bytes_name(cur: Node | None) -> str:
    if _node_type(cur) != "identifier" or cur is None or not cur.text:
        return ""
    return cur.text.decode("utf-8", errors="replace").strip()


def _root_table_from_def(def_node: Node, fallback: str) -> str:
    """Leftmost identifier owning *def_node* via its AST index chain."""
    cur = _peel_index_chain(_def_target_expr(def_node))
    return _raw_ident_bytes_name(cur) or fallback


def _member_visibility(
    def_node: Node, name: str, parent_name: str, exp: LuauFileExports
) -> tuple[str, bool]:
    root_owner = _root_table_from_def(def_node, parent_name)
    in_returned = root_owner in exp.returned_tables
    if not in_returned and root_owner in exp.local_bindings:
        return "private", False
    return ("public", in_returned) if _member_is_public_name(name) else ("private", False)


def _bool_visibility(exported: bool) -> tuple[str, bool]:
    return ("public", True) if exported else ("private", False)


def _is_exported_top_name(name: str, exp: LuauFileExports) -> bool:
    return name in exp.returned_tables or name in exp.returned_members


def _is_local_decl_node(def_node: Node) -> bool:
    return def_node.type == "variable_declaration" or _has_token(def_node, "local")


def _decl_visibility(def_node: Node, name: str, exp: LuauFileExports) -> tuple[str, bool]:
    is_returned = _is_exported_top_name(name, exp)
    if def_node.type == "assignment_statement":
        return "public", is_returned
    if _is_local_decl_node(def_node):
        return _bool_visibility(is_returned)
    return "public", False


def _top_level_visibility(def_node: Node, name: str, exp: LuauFileExports) -> tuple[str, bool]:
    if def_node.type == "type_definition":
        return _bool_visibility(_has_token(def_node, "export"))
    if def_node.type == "field":
        return _bool_visibility(_member_is_public_name(name))
    return _decl_visibility(def_node, name, exp)


def refine_luau_visibility(
    def_node: Node,
    name: str,
    parent_name: str | None,
    exports: LuauFileExports | None,
) -> tuple[str, bool]:
    """Return ``(visibility, is_exported_symbol)`` using Luau lexical ``local`` and ``return`` rules."""
    exp = exports or _EMPTY_EXPORTS
    if parent_name is not None:
        return _member_visibility(def_node, name, parent_name, exp)
    return _top_level_visibility(def_node, name, exp)


def _is_attr_preamble_line(stripped: bytes) -> bool:
    return not stripped or stripped.startswith((b"@", b"--"))


def _leading_attribute_lines(original_source: bytes, end_byte: int) -> list[bytes]:
    window = original_source[max(0, end_byte - 512) : min(end_byte, len(original_source))]
    lines: list[bytes] = []
    for raw_line in reversed(window.splitlines()):
        stripped = raw_line.strip()
        if not _is_attr_preamble_line(stripped):
            break
        if stripped.startswith(b"@"):
            lines.append(stripped)
    lines.reverse()
    return lines


def _step_quoted_attr(b: int, i: int, depth: int, quote: int) -> tuple[int, int, int]:
    if b == ord("\\"):
        return i + 2, depth, quote
    return i + 1, depth, (0 if b == quote else quote)


def _step_unquoted_attr(b: int, depth: int) -> tuple[int, int]:
    if b in (ord('"'), ord("'")):
        return depth, b
    return max(0, depth + _GROUP_DELTA.get(b, 0)), 0


def _advance_attr_char(raw: bytes, state: tuple[int, int, int]) -> tuple[int, int, int]:
    i, depth, quote = state
    b = raw[i]
    if quote:
        return _step_quoted_attr(b, i, depth, quote)
    new_depth, new_quote = _step_unquoted_attr(b, depth)
    return i + 1, new_depth, new_quote


def _append_trimmed_utf8(out: list[str], chunk: bytes) -> None:
    token = chunk.strip().decode("utf-8", errors="replace")
    if token:
        out.append(token)


def _is_top_level_comma(raw: bytes, state: tuple[int, int, int]) -> bool:
    i, depth, quote = state
    return not quote and depth == 0 and raw[i] == ord(",")


def _split_top_level_commas(raw: bytes) -> list[str]:
    parts: list[str] = []
    state = (0, 0, 0)
    start = 0
    while state[0] < len(raw):
        if _is_top_level_comma(raw, state):
            _append_trimmed_utf8(parts, raw[start : state[0]])
            start = state[0] + 1
            state = (state[0] + 1, 0, 0)
        else:
            state = _advance_attr_char(raw, state)
    _append_trimmed_utf8(parts, raw[start:])
    return parts


def _extract_attr_tokens(line: bytes) -> list[str]:
    out: list[str] = []
    for match in _ATTRIBUTE_TOKEN_RE.finditer(line):
        bare = match.group("bare")
        if bare is not None:
            out.append(bare.decode("utf-8", errors="replace"))
        else:
            out.extend(_split_top_level_commas(match.group("bracket") or b""))
    return out


def luau_leading_attributes(def_node: Node, original_source: bytes) -> list[str]:
    """Extract ``@native`` / ``@checked`` / ``@deprecated`` attributes blanked before *def_node*."""
    if not original_source or b"@" not in original_source:
        return []
    attrs: list[str] = []
    for line in _leading_attribute_lines(original_source, def_node.start_byte):
        attrs.extend(_extract_attr_tokens(line))
    return attrs


def _assigned_value_of(def_node: Node) -> Node | None:
    ntype = def_node.type
    if ntype == "field":
        return _unwrap_expr(def_node.child_by_field_name("value"))
    if ntype == "variable_declaration":
        return _rhs_of_assignment(_child_of_type(def_node, "assignment_statement"))
    return _rhs_of_assignment(def_node) if ntype == "assignment_statement" else None


def _callable_node_of(def_node: Node) -> Node:
    """Return the inner ``function_definition`` for assigned/table functions, else *def_node*."""
    val = _assigned_value_of(def_node)
    return val if val is not None and val.type == "function_definition" else def_node


def _orig_text(node: Node | None, src: str, original_source: bytes = b"") -> str:
    if node is None:
        return ""
    if original_source:
        return original_source[node.start_byte : node.end_byte].decode("utf-8", errors="replace")
    return node_text(node, src)


def _params_text_of(fn_node: Node, src: str, original_source: bytes) -> str:
    pnode = fn_node.child_by_field_name("parameters") or _child_of_type(fn_node, "parameters")
    return _orig_text(pnode, src, original_source).strip() if pnode is not None else "()"


def _params_child_index(children: list[Node]) -> int | None:
    return next((i for i, c in enumerate(children) if c.type == "parameters"), None)


def _valid_return_pair(nxt: Node, ret: Node) -> tuple[Node, Node] | None:
    if nxt.type != ":" or ret.type in ("block", "end", "comment"):
        return None
    return nxt, ret


def _return_type_nodes(def_node: Node) -> tuple[Node, Node] | None:
    children = _callable_node_of(def_node).children
    idx = _params_child_index(children)
    if idx is None or idx + 2 >= len(children):
        return None
    return _valid_return_pair(children[idx + 1], children[idx + 2])


def luau_return_type_suffix(def_node: Node, src: str, original_source: bytes = b"") -> str:
    """Extract `` -> ReturnType`` from a Luau function node's ``: Type`` annotation."""
    pair = _return_type_nodes(def_node)
    if pair is None:
        return ""
    nxt, ret = pair
    if original_source:
        raw_ret = original_source[nxt.end_byte : ret.end_byte].decode("utf-8", errors="replace")
        return f" -> {raw_ret.strip()}"
    return f" -> {node_text(ret, src).strip()}"


def _generics_text(node: Node, src: str, original_source: bytes = b"") -> str:
    generics = _child_of_type(node, "generic_type_list")
    return _orig_text(generics, src, original_source).strip()


def _first_line_signature(
    def_node: Node, name: str, src: str, original_source: bytes = b""
) -> str:
    text = _orig_text(def_node, src, original_source)
    first_line = text.splitlines()[0].strip() if text else name
    return first_line[:157] + "..." if len(first_line) > 160 else first_line


def _type_def_signature(
    def_node: Node, name: str, src: str, original_source: bytes = b""
) -> str:
    prefix = "export type" if _has_token(def_node, "export") else "type"
    tnode = def_node.child_by_field_name("name")
    spelled = _orig_text(tnode, src, original_source).strip() if tnode is not None else name
    return f"{prefix} {spelled}"


def _callable_tail(fn_node: Node, src: str, original_source: bytes) -> str:
    generics = _generics_text(fn_node, src, original_source)
    params = _params_text_of(fn_node, src, original_source)
    ret = luau_return_type_suffix(fn_node, src, original_source)
    return f"{generics}{params}{ret}"


def _func_decl_signature(
    def_node: Node, name: str, src: str, original_source: bytes = b""
) -> str:
    fn_name = def_node.child_by_field_name("name")
    spelled = _orig_text(fn_name, src, original_source).strip() if fn_name is not None else name
    local_kw = "local " if _has_token(def_node, "local") else ""
    return f"{local_kw}function {spelled}{_callable_tail(def_node, src, original_source)}"


_DIRECT_SIG_BUILDERS: dict[str, Callable[[Node, str, str, bytes], str]] = {
    "type_definition": _type_def_signature,
    "function_declaration": _func_decl_signature,
}


def luau_signature(
    def_node: Node,
    name: str,
    src: str,
    original_source: bytes = b"",
) -> str | None:
    """Build a Luau-specific human-readable symbol signature, or ``None`` for default."""
    builder = _DIRECT_SIG_BUILDERS.get(def_node.type)
    if builder is not None:
        return builder(def_node, name, src, original_source)
    fn = _callable_node_of(def_node)
    if fn.type == "function_definition":
        return f"function {name}{_callable_tail(fn, src, original_source)}"
    if def_node.type in ("variable_declaration", "assignment_statement"):
        return _first_line_signature(def_node, name, src, original_source)
    return None
