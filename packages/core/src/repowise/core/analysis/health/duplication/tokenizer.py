"""Tree-sitter token extraction for duplication detection.

The tokenizer walks a parsed tree and yields a stream of ``Token``s, one
per leaf node, excluding:

- whitespace-only nodes
- comment nodes (``comment``, ``line_comment``, ``block_comment``,
  ``doc_comment``)
- syntax-error and missing nodes
- import statements and re-exports (``export ... from``): every file opens
  with one, so they pair up without being duplicated logic

Two normalization knobs control how aggressive matching is:

- **identifiers** are normalized to a single placeholder ``ID`` so that
  ``foo`` and ``bar`` collide. This is the v1 default — it catches
  semantically-equivalent clones with renamed variables.
- **literals** (numbers, strings) are normalized to ``LIT`` for the same
  reason; string content is rarely the meaningful signal in a clone.

Operators and keywords pass through as their literal token text so we
preserve structure. A grammar that keeps its keywords out of the tree (COBOL:
``MOVE A TO B`` parses to the leaves ``A`` and ``B``) has them read back from
the text between a node's children (:data:`_HIDDEN_KEYWORD_LANGUAGES`), so
``MOVE`` and ``ADD`` over the same names are not one statement. Each
identifier token also keeps its raw text in ``Token.name`` so a hash match
can be checked against the real names.
"""

from __future__ import annotations

import re
import sys
from bisect import bisect_left
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from tree_sitter import Node


_COMMENT_KINDS = frozenset(
    {
        "comment",
        "line_comment",
        "block_comment",
        "doc_comment",
        "documentation_comment",
        "shebang",
    }
)

_IDENTIFIER_KINDS = frozenset(
    {
        "identifier",
        "property_identifier",
        "field_identifier",
        "shorthand_property_identifier",
        "type_identifier",
        "scoped_identifier",
        # PHP
        "name",
        # Swift
        "simple_identifier",
        # Shell
        "variable_name",
        # COBOL: a data or procedure name, and a data entry's name.
        "WORD",
        "entry_name",
    }
)

# Shell ``word`` covers flags and arguments as well as names; only a ``word``
# naming a command or function definition is an identifier.
_WORD_NAME_PARENTS = frozenset({"command_name", "function_definition"})

_LITERAL_KINDS = frozenset(
    {
        "string",
        "string_literal",
        "string_fragment",
        "raw_string_literal",
        "interpreted_string_literal",
        "integer",
        "float",
        "number",
        "integer_literal",
        "float_literal",
        "decimal_integer_literal",
        "decimal_floating_point_literal",
        "true",
        "false",
        "null",
        "nil",
        "None",
        "boolean",
        # Pascal (tree-sitter-pascal): numbers and strings are ``literalNumber``
        # / ``literalString``; ``True`` / ``False`` / ``Nil`` are named keyword
        # tokens (``kTrue`` / ``kFalse`` / ``kNil``), which fall through to the
        # raw-text branch below like any other keyword -- fine, since their
        # text is already the shortest possible normalized form.
        "literalNumber",
        "literalString",
    }
)


# Config "import" kinds that also cover real code: generic calls or commands
# (Ruby ``require``, shell ``source``) and GDScript's superclass clause.
_NOT_IMPORT_KINDS = frozenset({"call", "command", "function_call", "extends_statement"})


# Whether one node of a header kind is an import-like header.
HeaderTest = Callable[["Node"], bool]

# Statements that are not imports to the resolvers but tokenize the same in
# every file, so they are kept out of the hash stream here and not added to the
# shared language config. Java: every file of a package opens with the same
# ``package a.b;`` tokens, which anchored a clone at line 2.
_SKIPPED_WITH_IMPORTS: dict[str, frozenset[str]] = {
    "java": frozenset({"package_declaration"}),
    "kotlin": frozenset({"package_header"}),
    # ``namespace A.B;`` only: the block form wraps the file's code.
    "csharp": frozenset({"file_scoped_namespace_declaration"}),
}


def _named(field: str, names: frozenset[bytes], *, receiver: bool = True) -> HeaderTest:
    """A node whose *field* child spells one of *names* (and, unless
    *receiver*, that has no receiver: ``foo.require`` is a method call)."""

    def test(node: Node) -> bool:
        if not receiver and node.child_by_field_name("receiver") is not None:
            return False
        child = node.child_by_field_name(field)
        return child is not None and child.text in names

    return test


def _bodiless(node: Node) -> bool:
    return node.child_by_field_name("body") is None


#: Languages whose grammar leaves its keywords out of the tree, so the words
#: between a node's children are its keywords, with the words among them that
#: branch. Elsewhere that text is string content, a literal, never a keyword.
#: COBOL's ``SELECT`` names a file, so it is no branch there.
_HIDDEN_KEYWORD_LANGUAGES: dict[str, frozenset[str]] = {
    "cobol": frozenset({"IF", "ELSE", "WHEN", "EVALUATE", "AND", "OR", "UNTIL"}),
}
_HIDDEN_WORD = re.compile(rb"[A-Za-z0-9][A-Za-z0-9-]*")

# Import-like headers whose node kind also covers real code, so a kind alone
# cannot skip them: Ruby ``require 'x'`` is a ``call``, shell ``source x`` a
# ``command``, PHP ``namespace A;`` shares its kind with the block form.
_HEADER_NODES: dict[str, tuple[str, HeaderTest]] = {
    "ruby": (
        "call",
        _named(
            "method",
            frozenset({b"require", b"require_relative", b"load", b"autoload"}),
            receiver=False,
        ),
    ),
    "shell": ("command", _named("name", frozenset({b"source", b"."}))),
    "php": ("namespace_definition", _bodiless),
}


@dataclass(frozen=True, slots=True)
class Token:
    """One AST token with the source location of its origin node."""

    kind: str  # normalized token category or literal text
    start_line: int  # 1-indexed
    end_line: int  # 1-indexed
    start_byte: int
    end_byte: int
    name: str = ""  # raw identifier text; empty for every other token


def import_node_kinds(language: str) -> frozenset[str]:
    """The language's import statement node kinds, minus ones that are real
    code, plus the statements skipped along with them."""
    from repowise.core.ingestion.language_configs import LANGUAGE_CONFIGS

    config = LANGUAGE_CONFIGS.get(language)
    if config is None:
        return frozenset()
    kinds = frozenset(config.import_node_types) - _NOT_IMPORT_KINDS
    return kinds | _SKIPPED_WITH_IMPORTS.get(language, frozenset())


_NEWLINE = re.compile(rb"\n")

# One leaf token in ``Token`` field order: (kind, start_line, end_line,
# start_byte, end_byte, name).
TokenRow = tuple[str, int, int, int, int, str]


def token_rows(
    root: Node,
    source: bytes,
    skip_kinds: frozenset[str] = frozenset(),
    header: tuple[str, HeaderTest] | None = None,
    hidden_keywords: bool = False,
) -> list[TokenRow]:
    """Walk *root* and return one ``TokenRow`` per kept leaf, in source order.

    Dropped: comments, parse-error leaves, whitespace-only leaves, and whole
    subtrees whose kind is in *skip_kinds* (import statements) or that are
    re-exports. A clone scan walks every node of every file, so this is a
    cursor walk that reads each node's attributes once and emits plain
    tuples; ``tokenize_tree`` wraps them in ``Token`` for callers that want
    objects. With *hidden_keywords*, the words between a node's children are
    kept too, upper-cased, as keyword tokens.
    """
    header_kind, is_header = header or ("", None)
    out: list[TokenRow] = []
    append = out.append
    intern = sys.intern
    # A node's row is the number of newlines before its byte offset, which
    # a C bisect answers faster than building tree-sitter Point objects.
    newlines = [m.start() for m in _NEWLINE.finditer(source)]
    cursor = root.walk()
    while True:
        node = cursor.node
        ntype = node.type
        child_count = node.child_count
        if not (
            ntype in _COMMENT_KINDS
            # Tree-sitter exposes ERROR / MISSING for parse errors - drop them
            # so a single broken file can't pollute the hash stream.
            or (child_count == 0 and node.has_error)
            or ntype in skip_kinds
            or (is_header is not None and ntype == header_kind and is_header(node))
            # JS/TS ``export { a } from "./b"``: an import in all but name.
            or (ntype == "export_statement" and node.child_by_field_name("source") is not None)
        ):
            if child_count == 0:
                start_byte = node.start_byte
                end_byte = node.end_byte
                name = ""
                if ntype in _IDENTIFIER_KINDS or (
                    ntype == "word"
                    and node.parent is not None
                    and node.parent.type in _WORD_NAME_PARENTS
                ):
                    kind = "ID"
                    name = intern(source[start_byte:end_byte].decode("utf-8", errors="replace"))
                elif ntype in _LITERAL_KINDS:
                    kind = "LIT"
                else:
                    # Raw token text for operators / keywords / punctuation.
                    # Interned: a repo-sized population of equal spellings
                    # becomes one object per distinct spelling.
                    text = source[start_byte:end_byte]
                    kind = intern(text.decode("utf-8", errors="replace")) if text.strip() else ""
                if kind:
                    append(
                        (
                            kind,
                            bisect_left(newlines, start_byte) + 1,
                            bisect_left(newlines, end_byte) + 1,
                            start_byte,
                            end_byte,
                            name,
                        )
                    )
            else:
                if hidden_keywords:
                    _hidden_rows(node, source, newlines, append)
                if cursor.goto_first_child():
                    continue
        while not cursor.goto_next_sibling():
            if not cursor.goto_parent():
                if hidden_keywords:
                    out.sort(key=lambda row: row[3])
                return out


def _hidden_rows(
    node: Node, source: bytes, newlines: list[int], append: Callable[[TokenRow], None]
) -> None:
    """A row per word in the text between *node*'s children (and its edges):
    the keywords a grammar matched without making them nodes."""
    gaps, pos = [], node.start_byte
    for child in node.children:
        gaps.append((pos, child.start_byte))
        pos = max(pos, child.end_byte)
    gaps.append((pos, node.end_byte))
    for lo, hi in gaps:
        for m in _HIDDEN_WORD.finditer(source, lo, hi) if hi > lo else ():
            start, stop = m.start(), m.end()
            append(
                (
                    sys.intern(m.group().decode("ascii", "replace").upper()),
                    bisect_left(newlines, start) + 1,
                    bisect_left(newlines, stop) + 1,
                    start,
                    stop,
                    "",
                )
            )


def tokenize_tree(
    root: Node, source: bytes, skip_kinds: frozenset[str] = frozenset()
) -> list[Token]:
    """Walk *root* and return the flattened token list (see ``token_rows``)."""
    return [Token(*row) for row in token_rows(root, source, skip_kinds)]


def tokenize_file(language: str, source: bytes, path: str | None = None) -> list[Token]:
    """Parse *source* and return its normalized token stream (see ``tokenize_file_rows``)."""
    return [Token(*row) for row in tokenize_file_rows(language, source, path)]


def tokenize_file_rows(language: str, source: bytes, path: str | None = None) -> list[TokenRow]:
    """Parse *source* and return its normalized token rows.

    Returns an empty list when the language is unsupported or parsing
    fails — callers treat that as "no clone candidates from this file".
    ``path`` selects the grammar where the language tag does not settle it
    (a ``.tsx`` file is tagged ``typescript`` and needs the JSX grammar) and
    gates Pascal's project-file sanitizer. Omitting it costs both.
    """
    parsed = parse_source(language, source, path)
    if parsed is None:
        return []
    root, source = parsed
    return tree_token_rows(language, root, source)


def tree_token_rows(language: str, root: Node, source: bytes) -> list[TokenRow]:
    """:func:`tokenize_file_rows` over a tree the caller already parsed from *source*."""
    return token_rows(
        root,
        source,
        import_node_kinds(language),
        _HEADER_NODES.get(language),
        hidden_keywords=language in _HIDDEN_KEYWORD_LANGUAGES,
    )


def import_kinds_signature() -> str:
    """Every language's dropped import kinds, by value, for a cache key.

    They come from ingestion's language configs, so a cache fingerprinting
    only this module's code would miss a change to them.
    """
    from repowise.core.ingestion.language_configs import LANGUAGE_CONFIGS

    return repr(sorted((lang, sorted(import_node_kinds(lang))) for lang in LANGUAGE_CONFIGS))


# Leaf tokens that branch, and nodes that pass code as a value. A clone with
# none of either is declaration: signatures, tables, constructor chains.
_DECISION_TOKENS = frozenset(
    {
        "if", "else", "elif", "for", "foreach", "while", "switch", "case", "select",
        "match", "when", "try", "catch", "except", "and", "or", "&&", "||", "?", "??", "?.",
    }
)  # fmt: skip
_CALLBACK_KINDS = frozenset(
    {
        "lambda",
        "lambda_expression",
        "arrow_function",
        "func_literal",
        "closure_expression",
        "anonymous_function",
        "function_expression",
        "anonymous_function_expression",
        "anonymous_method_expression",
    }
)


def decision_lines(language: str, source: bytes, path: str | None = None) -> frozenset[int] | None:
    """The 1-indexed lines holding a branch token or the start of a lambda.

    ``None`` when the file cannot be parsed, so a caller can tell "no
    decisions" from "not known".
    """
    parsed = parse_source(language, source, path)
    if parsed is None:
        return None
    root, _source = parsed
    if language in _HIDDEN_KEYWORD_LANGUAGES:
        # Its branch words are text, not leaves: read them off the token rows.
        branches = _HIDDEN_KEYWORD_LANGUAGES[language]
        rows = tree_token_rows(language, root, _source)
        return frozenset(row[1] for row in rows if row[0] in branches)
    lines: set[int] = set()
    cursor = root.walk()
    while True:
        node = cursor.node
        ntype = node.type
        if ntype in _CALLBACK_KINDS or (node.child_count == 0 and ntype in _DECISION_TOKENS):
            lines.add(node.start_point[0] + 1)
        if cursor.goto_first_child():
            continue
        while not cursor.goto_next_sibling():
            if not cursor.goto_parent():
                return frozenset(lines)


def parse_source(language: str, source: bytes, path: str | None) -> tuple[Node, bytes] | None:
    """The tree root and the buffer it was parsed from, or ``None``."""
    try:
        from tree_sitter import Parser

        from repowise.core.ingestion.parser import _get_language, grammar_tag_for
    except Exception:
        return None

    grammar = _get_language(grammar_tag_for(language, path or ""))
    if grammar is None:
        return None
    try:
        from repowise.core.ingestion.sfc_source import prepare_source

        parser = Parser(grammar)
        # Markup-blanked TS buffer for SFCs, identical offsets; Pascal's
        # project-file sanitizer for that language. No-op else.
        source = prepare_source(language, source, path=path)
        tree = parser.parse(source)
    except Exception:
        return None
    return tree.root_node, source
