"""C# 14 extension blocks, which the bundled C# grammar predates.

Inside a static class, the grammar parses ``extension(string value) { ... }``
as a ``constructor_declaration`` named ``extension`` and the members of the
block as ``local_function_statement`` nodes in its body, without an error:

  - the symbol pass emits one bogus method named ``extension``;
  - the members never become symbols, so nothing sees them.

A static class cannot declare an instance constructor, so the shape never
matches real code. Each member becomes a method of the holder class, written
like the classic extension method the compiler lowers it to:

  - ``public bool IsBlank()`` → ``IsBlank(this string value) -> bool``
  - ``public static string Create(int n)`` → ``Create(int n) -> string``, with
    ``extension_receiver`` naming the block's type, so a call on a repository
    type (``Order.Create(3)``) can still find it

``drop_extension_block_symbols`` removes the bogus ``extension`` method.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ...models import FileInfo, Symbol
from ...type_names import csharp_extension_receiver
from ..helpers import node_text
from ._helpers import build_synthetic_symbol

if TYPE_CHECKING:
    from collections.abc import Iterator

    from tree_sitter import Node


_EXTENSION = "extension"
_ACCESS = ("public", "internal", "protected", "private")


def _modifiers(node: Node, src: str) -> list[str]:
    return [node_text(c, src).strip() for c in node.children if c.type == "modifier"]


def _extension_blocks(root: Node, src: str) -> Iterator[tuple[Node, str]]:
    """``(block, holder class name)`` for each extension block in the file."""
    if _EXTENSION not in src:
        return
    stack: list[Node] = [root]
    while stack:
        node = stack.pop()
        if node.type == "class_declaration":
            name_node = node.child_by_field_name("name")
            holder = node_text(name_node, src).strip() if name_node is not None else ""
            body = node.child_by_field_name("body")
            if holder and holder != _EXTENSION and "static" in _modifiers(node, src) and body:
                for member in body.children:
                    if _is_clean_extension_block(member, src):
                        yield member, holder
        stack.extend(node.children)


def _is_clean_extension_block(member: Node, src: str) -> bool:
    """Whether a class member is an extension block that parsed without errors.

    tree-sitter-c-sharp 0.23 parses a block as a ``constructor_declaration``
    named ``extension``; 0.24 parses it as its own ``extension_declaration``,
    which has no name field. A block that does not parse cleanly (extension
    properties, a generic ``extension<T>``) keeps its current handling.
    """
    if member.has_error:
        return False
    if member.type == "extension_declaration":
        return True
    if member.type != "constructor_declaration":
        return False
    member_name = member.child_by_field_name("name")
    return member_name is not None and node_text(member_name, src) == _EXTENSION


def _member_symbol(
    member: Node, receiver: str, holder: str, src: str, file_info: FileInfo
) -> Symbol | None:
    name_node = member.child_by_field_name("name")
    params_node = member.child_by_field_name("parameters")
    if name_node is None or params_node is None:
        return None
    name = node_text(name_node, src).strip()
    params = node_text(params_node, src).strip()
    modifiers = _modifiers(member, src)
    is_static = "static" in modifiers
    if not is_static:
        rest = params[1:-1].strip()
        params = f"(this {receiver}{', ' + rest if rest else ''})"
    # A 0.23 ``local_function_statement`` names its return type ``type``; a
    # 0.24 ``method_declaration`` names it ``returns``.
    type_node = member.child_by_field_name("type") or member.child_by_field_name("returns")
    returns = f" -> {node_text(type_node, src).strip()}" if type_node is not None else ""
    symbol = build_synthetic_symbol(
        name=name,
        kind="method",
        signature=f"{name}{params}{returns}",
        start_line=member.start_point[0] + 1,
        end_line=member.end_point[0] + 1,
        file_info=file_info,
        parent_name=holder,
        visibility=next((m for m in modifiers if m in _ACCESS), "private"),
    )
    # Every extension member compiles to a static method of the holder.
    symbol.modifiers = tuple(modifiers) if is_static else (*modifiers, "static")
    if is_static:
        # No ``this`` parameter carries the type, so record it beside the
        # signature, read the way a classic receiver is.
        symbol.extension_receiver = csharp_extension_receiver(f"{name}(this {receiver})")
    return symbol


def csharp_extension_block_symbols(root: Node, src: str, file_info: FileInfo) -> list[Symbol]:
    """Emit each member of an extension block as a method of its holder class."""
    out: list[Symbol] = []
    for block, holder in _extension_blocks(root, src):
        shape = _block_shape(block, src)
        if shape is None:
            continue
        receiver, body, member_type = shape
        for member in body.children:
            if member.type == member_type:
                symbol = _member_symbol(member, receiver, holder, src, file_info)
                if symbol is not None:
                    out.append(symbol)
    return out


def _block_shape(block: Node, src: str) -> tuple[str, Node, str] | None:
    """``(receiver text, body, member node type)`` of a block, for either grammar."""
    if block.type == "extension_declaration":
        receiver_node = next(
            (c for c in block.named_children if c.type == "receiver_parameter"), None
        )
        body = next((c for c in block.named_children if c.type == "extension_body"), None)
        if receiver_node is None or body is None:
            return None
        receiver = node_text(receiver_node, src).strip()
        member_type = "method_declaration"
    else:
        params_node = block.child_by_field_name("parameters")
        body = block.child_by_field_name("body")
        if params_node is None or body is None:
            return None
        receiver = node_text(params_node, src).strip()[1:-1].strip()
        member_type = "local_function_statement"
    return (receiver, body, member_type) if receiver else None


def rewrite_extension_block_members(
    symbols: list[Symbol], root: Node, src: str, file_info: FileInfo
) -> list[Symbol]:
    """Give block members the grammar already emitted the lowered extension shape.

    On tree-sitter-c-sharp 0.24 the members of a block are ordinary
    ``method_declaration`` nodes, so the symbol pass emits them itself, as
    ``IsBlank() -> bool`` with no ``this``. The synthetic copy is then dropped
    as a duplicate id. Rewrite that emitted symbol in place instead.
    """
    synthetic = csharp_extension_block_symbols(root, src, file_info)
    if not synthetic:
        return symbols
    lowered = {(s.parent_name, s.name, s.start_line): s for s in synthetic}
    # The emitted member comes first and its synthetic copy after it, so the
    # first symbol seen for a member is the one kept.
    seen: set[tuple[str | None, str, int]] = set()
    out: list[Symbol] = []
    for sym in symbols:
        key = (sym.parent_name, sym.name, sym.start_line)
        target = lowered.get(key)
        if target is None or sym.kind != "method":
            out.append(sym)
            continue
        if key in seen:
            continue
        seen.add(key)
        sym.signature = target.signature
        sym.modifiers = target.modifiers
        sym.extension_receiver = target.extension_receiver
        out.append(sym)
    return out


def drop_extension_block_symbols(symbols: list[Symbol], root: Node, src: str) -> list[Symbol]:
    """Remove the ``extension`` method the symbol pass makes of each block."""
    blocks = {(holder, block.start_point[0] + 1) for block, holder in _extension_blocks(root, src)}
    if not blocks:
        return symbols
    return [
        s
        for s in symbols
        if not (
            s.name == _EXTENSION
            and s.kind == "method"
            and any(
                holder == s.parent_name and s.start_line <= line <= s.end_line
                for holder, line in blocks
            )
        )
    ]
