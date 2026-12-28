"""Rust items inside brace-bodied macro blocks at file or module scope.

tree-sitter parses a macro body as a ``token_tree`` of loose tokens, so a
``fn``/``struct``/``impl`` wrapped in a ``cfg_rt! { ... }``-style block
never becomes a symbol: tokio's ``blocking.rs`` indexes zero symbols
because both of its blocks wrap every item, including the public
``spawn_blocking``.

The provider re-parses each qualifying block's interior as Rust, with
everything outside blanked (newlines kept) so lines and byte offsets stay
true, and emits the items with the existing ``rust.scm`` queries. Enclosing
``mod`` wrappers are kept as framing so items inside
``mod foo { cfg_rt! { ... } }`` keep ``foo`` as their parent. Nested blocks
(``cfg_a! { cfg_b! { ... } }``) expand in the same pass: every qualifying
interior is copied into one blanked buffer, so one re-parse covers them
all. The blanked re-parse runs before calls are extracted, so calls inside
those bodies attach to the new function, not the file.

Each item's decorators lead with the blocks it sits in (``cfg_rt!``), so the
variants two blocks declare of one name get their own ids, as ``#[cfg(..)]``
variants do.

Out of scope by design: ``macro_rules!`` definitions (templates with
``$var``), ``(...)``/``[...]`` calls such as ``vec![]``, and the ``cfg_if!``
mod imports and ``include!`` handled elsewhere.

The re-parse imports its parser helpers lazily: ``language_configs`` reaches
this package through the heritage extractors, so a top-level import of it
(or of ``parser.symbols``) would be circular.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, NamedTuple

from ...models import FileInfo, Symbol
from ..helpers import node_text

if TYPE_CHECKING:
    from tree_sitter import Node

# Brace-bodied invocations of these names are never expanded: a
# ``macro_rules!`` body is a template, ``cfg_if!`` branches feed the mod
# importer, and ``include!`` pulls another file's items in.
_SKIP_MACROS = frozenset({"macro_rules", "cfg_if", "include"})


def rust_macro_item_symbols(root: Node, src: str, file_info: FileInfo) -> list[Symbol]:
    """Emit the items a file's brace-bodied macro blocks wrap."""
    # Cheap reject: no ``!`` means no macro invocation of any kind.
    if "!" not in src:
        return []
    blocks = _qualifying_blocks(root, src)
    if not blocks:
        return []
    blanked = _blanked_source(src, blocks)
    if blanked is None:
        return []

    # Imported here: language_configs reaches this package through the
    # heritage extractors, and parser.symbols imports this package, so
    # top-level imports of either would be circular.
    from ...language_configs import LANGUAGE_CONFIGS
    from ...parser.grammars import (
        _get_language,
        _load_compiled_query,
        _parse_tree,
        grammar_tag_for,
    )
    from ...parser.symbols import _extract_symbols
    from ...parser_helpers import _run_query

    grammar_tag = grammar_tag_for("rust", file_info.path)
    language = _get_language(grammar_tag)
    if language is None:
        return []
    inner_root, _errors, _tag, _language = _parse_tree("rust", language, grammar_tag, blanked)
    query = _load_compiled_query("rust", grammar_tag)
    if query is None:
        return []
    matches = _run_query(query, inner_root)
    text = blanked.decode("utf-8", errors="replace")
    out: list[Symbol] = []
    for names, wrapped in _by_enclosing_blocks(matches, blocks).items():
        for symbol in _extract_symbols(wrapped, LANGUAGE_CONFIGS["rust"], file_info, text):
            symbol.decorators = [*(f"{name}!" for name in names), *symbol.decorators]
            out.append(symbol)
    return out


def _by_enclosing_blocks(
    matches: list[dict], blocks: list[_Block]
) -> dict[tuple[str, ...], list[dict]]:
    """*matches* grouped by the names of the blocks around each item, outermost first.

    An item in no block is the ``mod`` framing, which the file's own parse
    already gave. ``mod x;`` declares a file, whose own symbols answer for it: a
    symbol here would hide the function a ``pub use x::x`` beside it re-exports.
    """
    out: dict[tuple[str, ...], list[dict]] = {}
    for captures in matches:
        node = next(iter(captures.get("symbol.def", ())), None)
        if node is None or (
            node.type == "mod_item" and node.child_by_field_name("body") is None
        ):
            continue
        names = tuple(
            _last_segment(block.name)
            for block in blocks
            if block.tree.start_byte <= node.start_byte < block.tree.end_byte
        )
        if names:
            out.setdefault(names, []).append(captures)
    return out


def _qualifying_blocks(root: Node, src: str) -> list[_Block]:
    """Brace-bodied macro invocations at file or module scope, nested included."""
    out: list[_Block] = []
    _collect_blocks(root, src, in_block=False, out=out)
    return out


class _Block(NamedTuple):
    """One macro block to expand: its name, brace tree, framing and anchor.

    ``anchor`` is the node to walk up from for enclosing ``mod`` items: the
    invocation node itself, or the brace tree for a nested block, whose
    invocation is loose tokens rather than a node.
    """

    name: str
    tree: Node
    framing: list[tuple[int, int]]
    anchor: Node


def _collect_blocks(node: Node, src: str, *, in_block: bool, out: list[_Block]) -> None:
    """Walk only the containers that can hold a file- or module-scope item."""
    if node.type == "macro_invocation" and _in_item_scope(node, in_block):
        tree = _token_tree(node)
        name = _macro_name(node, src)
        if tree is not None and _last_segment(name) not in _SKIP_MACROS and _is_brace_tree(tree, src):
            out.append(_Block(name, tree, _framing_spans(node, tree), node))
            # Nested blocks inside this one expand too.
            _collect_nested(tree, src, out)
            return
    if node.type == "source_file":
        scope = True
    elif node.type == "mod_item":
        # A mod's body list holds the invocation; the list itself checks
        # that its parent is a mod.
        scope = True
    elif node.type == "declaration_list":
        # Only a ``mod`` body's list: an ``impl``/``trait``/``extern`` list
        # holds methods, whose macro-wrapped items are out of scope.
        scope = node.parent is not None and node.parent.type == "mod_item"
    elif node.type == "token_tree":
        scope = in_block
    else:
        return
    if scope:
        for child in node.children:
            _collect_blocks(child, src, in_block=in_block, out=out)


def _collect_nested(tree: Node, src: str, out: list[_Block]) -> None:
    """Find ``name ! { ... }`` invocations among a token tree's loose tokens.

    A nested invocation is not a ``macro_invocation`` node: inside a token
    tree it stays an identifier, a ``!`` and a ``token_tree``.
    """
    children = tree.children
    i = 0
    while i + 2 < len(children):
        name_node, bang, body = children[i], children[i + 1], children[i + 2]
        if (
            name_node.type in ("identifier", "scoped_identifier")
            and bang.type == "!"
            and body.type == "token_tree"
        ):
            name = node_text(name_node, src).strip()
            if name not in _SKIP_MACROS and _is_brace_tree(body, src):
                framing = [
                    (name_node.start_byte, name_node.end_byte),
                    (bang.start_byte, bang.end_byte),
                    (body.children[0].start_byte, body.children[0].end_byte),
                    (body.children[-1].start_byte, body.children[-1].end_byte),
                ]
                out.append(_Block(name, body, framing, body))
                _collect_nested(body, src, out)
            i += 3
        else:
            i += 1


def _in_item_scope(node: Node, in_block: bool) -> bool:
    """True when *node* sits where an item belongs: file, mod, or a block."""
    if in_block:
        return True
    parent = node.parent
    if parent is None:
        return False
    if parent.type == "source_file":
        return True
    return parent.type == "declaration_list" and (
        parent.parent is not None and parent.parent.type == "mod_item"
    )


def _token_tree(node: Node) -> Node | None:
    """The invocation's ``token_tree`` child, if it has one."""
    for child in node.children:
        if child.type == "token_tree":
            return child
    return None


def _macro_name(node: Node, src: str) -> str:
    """The invoked macro's path, e.g. ``cfg_rt`` or ``foo::bar``."""
    macro = node.child_by_field_name("macro")
    if macro is None:
        named = node.named_children
        macro = named[0] if named else None
    return node_text(macro, src).strip()


def _last_segment(path: str) -> str:
    """``cfg_if`` of ``cfg_if::cfg_if``."""
    return path.rpartition("::")[2].strip()


def _is_brace_tree(tree: Node, src: str) -> bool:
    """True when the token tree is ``{ ... }`` rather than ``(...)``/``[...]``."""
    children = tree.children
    if len(children) < 2:
        return False
    return node_text(children[0], src) == "{" and node_text(children[-1], src) == "}"


def _blanked_source(src: str, blocks: list[_Block]) -> bytes | None:
    """The source with only macro-block interiors and ``mod`` framing kept.

    Everything else becomes spaces, newlines kept, so the re-parse's lines
    and byte offsets match the original file exactly.
    """
    raw = src.encode("utf-8")
    kept = bytearray(_spaces(raw))
    for block in blocks:
        for start, end in _kept_spans(block):
            kept[start:end] = raw[start:end]
    # Then blank every invocation's framing (name, ``!``, braces): a nested
    # one's sits inside its outer block's interior, and must not survive.
    for block in blocks:
        for start, end in block.framing:
            kept[start:end] = _spaces(kept[start:end])
    return bytes(kept)


def _spaces(text: bytes | bytearray) -> bytes:
    """*text* with every byte but a newline turned into a space."""
    return bytes(0x0A if byte == 0x0A else 0x20 for byte in text)


def _kept_spans(block: _Block) -> list[tuple[int, int]]:
    """Byte spans of *block*'s interior, and of the ``mod`` framing around it."""
    children = block.tree.children
    if len(children) < 2:
        return []
    spans = [(children[0].end_byte, children[-1].start_byte)]
    # Enclosing ``mod`` framing, so items keep their mod parent.
    ancestor = block.anchor.parent
    while ancestor is not None:
        body = ancestor.child_by_field_name("body") if ancestor.type == "mod_item" else None
        if body is not None:
            spans.append((ancestor.start_byte, body.start_byte + 1))
            spans.append((body.end_byte - 1, ancestor.end_byte))
        ancestor = ancestor.parent
    return spans


def _framing_spans(block: Node, tree: Node) -> list[tuple[int, int]]:
    """Byte spans of the invocation's name, ``!`` and braces."""
    spans: list[tuple[int, int]] = []
    macro = block.child_by_field_name("macro")
    if macro is None:
        named = block.named_children
        macro = named[0] if named else None
    if macro is not None:
        spans.append((macro.start_byte, macro.end_byte))
    for child in block.children:
        if child.type == "!":
            spans.append((child.start_byte, child.end_byte))
    if len(tree.children) >= 2:
        first, last = tree.children[0], tree.children[-1]
        spans.append((first.start_byte, first.end_byte))
        spans.append((last.start_byte, last.end_byte))
    return spans
