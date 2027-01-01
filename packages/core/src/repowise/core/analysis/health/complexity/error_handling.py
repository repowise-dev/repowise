"""Error-handling anti-pattern detection (``error_handling`` biomarker).

Ported from the bench-validated detector (24/24 fixtures across 11
languages). Precision-first: every detector targets the unambiguous
shape and degrades to "no signal" rather than guessing.

``_eh_visit`` runs on each node of the walker's single file scan, emitting one
``ErrorHandlingHit`` per swallowed catch / bare except / Rust panic-unwrap /
Go err-swallow it finds, anywhere in the file (not just function bodies).
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from repowise.core.rust_test_code import attr_is_test

from . import rust_unwrap
from .languages import LanguageNodeMap
from .models import ErrorHandlingHit

if TYPE_CHECKING:
    from tree_sitter import Node

# Block-like body node types of a catch/except clause.
_EH_BLOCK_KINDS = frozenset({"block", "statement_block", "compound_statement"})
# Statement node types that count as "no real handling" inside a catch body.
_EH_TRIVIAL_STMT = frozenset(
    {"comment", "pass_statement", "line_comment", "block_comment", "multiline_comment"}
)
# Statements that raise (``LanguageNodeMap.raise_kinds`` has none for Kotlin and
# Dart), and the blocks one can follow a ``try`` in. Naming the
# blocks keeps Kotlin's ``try { .. } catch (..) {} ?: throw ..`` out: there the
# ``throw`` is an operand, which an empty handler does not reach.
_EH_RAISE_KINDS = frozenset({"raise_statement", "throw_statement", "throw_expression"})
_EH_SEQUENCE_KINDS = _EH_BLOCK_KINDS | {"module", "program"}
_EH_FINALLY_KINDS = frozenset({"finally_clause", "finally_block"})
# How a ``finally`` that leaves early is spelled, across grammars.
_EH_LEAVES = ("return_", "break_", "continue_", "goto_", "jump_", "yield_", "labeled_")
# Rust: each of these is a latent panic-on-error.
_RUST_UNWRAP_METHODS = frozenset({"unwrap", "expect", "unwrap_unchecked"})
#: Shared with the dataflow pass's error exits (``dataflow.raises``).
RUST_PANIC_MACROS = frozenset({"panic", "unreachable", "todo", "unimplemented"})
#: Python handler types that catch every ordinary exception; only the second
#: also catches the interpreter's exit signals.
PY_CATCH_ALL = ("Exception", "BaseException")
# Exceptions an empty handler may drop on purpose, so a handler catching only
# these is not swallowing. Cancellation is a stop signal, not an error:
# dropping it after cancelling a task is deliberate. The other Python types
# each name one expected outcome, the ``contextlib.suppress`` idiom: an
# optional import, a delete/remove/kill that finds nothing there, a mkdir that
# finds the folder there, an exhausted iterator, a non-blocking call with
# nothing ready, a reader that closed the pipe, a Ctrl-C ending a run quietly.
_EXPECTED_TYPES = {
    "python": frozenset(
        {
            "CancelledError",
            "ImportError",
            "ModuleNotFoundError",
            "KeyError",
            "FileNotFoundError",
            "FileExistsError",
            "ProcessLookupError",
            "StopIteration",
            "StopAsyncIteration",
            "BlockingIOError",
            "BrokenPipeError",
            "KeyboardInterrupt",
        }
    ),
    "csharp": frozenset({"OperationCanceledException", "TaskCanceledException"}),
}
# A docstring or comment that states the handler's fallback: "best-effort",
# "never raises", "returns None on failure", "falls back to X if it cannot".
# The failure condition must follow within one clause, so "returns X if the key
# exists; raises on error" and "does not raise ValueError" do not match.
_FALLBACK_DOC_RE = re.compile(
    r"best[- ]effort"
    r"|\b(?:never|does\s+not|doesn't|will\s+not|won't)\s+raises?"
    r"(?=\s*(?:[.;,]|$|(?:an?|any)\s+(?:exception|error)))"
    r"|\b(?:returns?|returning|fall(?:s|ing)?\s+back)\b[^.;,]{0,60}?"
    r"(?:\b(?:on|upon)\s+(?:any\s+)?(?:failure|errors?|exceptions?)\b"
    r"|\b(?:if|when)\s+(?:\w+\s+){0,4}?(?:fails?|failed|cannot|can't|could\s+not|couldn't)\b)",
    re.IGNORECASE | re.MULTILINE,
)
# Go calls whose dropped error is a deliberate choice (``_eh_go_deliberate_discard``).
_GO_STRCONV_PARSERS = frozenset(
    {"Atoi", "ParseInt", "ParseUint", "ParseFloat", "ParseBool", "ParseComplex"}
)
_GO_WRITER_METHODS = frozenset({"Write", "WriteString", "WriteByte", "WriteRune", "WriteTo"})
_GO_WRITE_FUNCS = {
    "fmt": frozenset({"Fprint", "Fprintf", "Fprintln"}),
    "io": frozenset({"WriteString"}),
}
# Stdlib calls whose last result is a bool or int, not an ``error``: a blank in
# that slot drops an ``ok``/``found`` flag (``before, after, _ := strings.Cut(s, "=")``).
_GO_NON_ERROR_LAST = {
    "strings": frozenset({"Cut", "CutPrefix", "CutSuffix"}),
    "bytes": frozenset({"Cut", "CutPrefix", "CutSuffix"}),
    "runtime": frozenset({"Caller"}),
}
# A logger's name: ``logger``, ``log``, ``logging``, ``app_log``, ``_LOGGER``
# (not ``catalog`` or ``dialog``), and its methods at a level someone reads;
# ``debug`` is off in production, so it reports nothing.
_PY_LOGGER_RE = re.compile(r"(?:^|_)log(?:ger|ging)?$", re.IGNORECASE)
_PY_LOG_METHODS = frozenset(
    {"info", "warning", "warn", "error", "exception", "critical", "fatal", "log"}
)
# A comment that is a tool pragma or a to-do, not a reason for dropping the error.
_EH_NOT_A_REASON_RE = re.compile(
    r"^(?:type:|pylint:|ts-|(?:noqa|nosec|pragma|eslint|istanbul|nosonar|nolint|rubocop"
    r"|todo|fixme|xxx|hack)\b)",
    re.IGNORECASE,
)
# Ceiling: a reason is told apart from a label ("ignore", "expected") by its
# length alone. Upgrade path: a lexicon of intent words if labels slip through.
_EH_REASON_MIN_WORDS = 3


def _eh_text(node: Node) -> str:
    return (node.text or b"").decode("utf-8", errors="replace")


def _eh_named(node: Node) -> list[Node]:
    return [c for c in node.children if c.is_named]


def _eh_find_body_block(clause: Node) -> Node | None:
    """The block-like child of a catch/except clause (its handler body)."""
    for c in clause.children:
        if c.type in _EH_BLOCK_KINDS:
            return c
    # Kotlin catch_block / some grammars nest the block one level down.
    for c in clause.children:
        for g in c.children:
            if g.type in _EH_BLOCK_KINDS:
                return g
    return None


def _eh_is_trivial_stmt(stmt: Node, language: str) -> bool:
    if stmt.type in _EH_TRIVIAL_STMT:
        return True
    if language == "python" and stmt.type == "expression_statement":
        inner = _eh_named(stmt)
        if not inner:
            return True
        # ``...`` or a docstring as the entire statement.
        if inner[0].type in ("ellipsis", "string"):
            return True
    return False


def _eh_real_stmts(block: Node, language: str) -> list[Node]:
    return [c for c in _eh_named(block) if not _eh_is_trivial_stmt(c, language)]


def _eh_body_is_swallowed(block: Node, language: str) -> bool:
    return not _eh_real_stmts(block, language)


# Grammars whose handler body is not a block-like child of the catch node, so
# ``_eh_find_body_block`` cannot see it. Each lookup answers "is this handler
# empty?" directly: the body node is absent altogether when the handler is empty.


def _eh_ruby_rescue_empty(clause: Node) -> bool:
    """Ruby ``rescue``: the body is its ``then`` child, absent when empty."""
    body = clause.child_by_field_name("body")
    return body is None or _eh_body_is_swallowed(body, "ruby")


def _eh_swift_catch_empty(clause: Node) -> bool:
    """Swift ``catch_block``: the body is its ``statements`` child, absent when empty."""
    stmts = next((c for c in clause.children if c.type == "statements"), None)
    return stmts is None or _eh_body_is_swallowed(stmts, "swift")


def _eh_dart_catch_empty(clause: Node) -> bool:
    """Dart ``catch_clause``: the handler ``block`` is its next sibling in the
    ``try_statement``, not its child."""
    sib = clause.next_named_sibling
    while sib is not None and sib.type == "comment":
        sib = sib.next_named_sibling
    return sib is not None and sib.type == "block" and _eh_body_is_swallowed(sib, "dart")


_EH_EMPTY_HANDLER = {
    "ruby": _eh_ruby_rescue_empty,
    "swift": _eh_swift_catch_empty,
    "dart": _eh_dart_catch_empty,
}

# Handler shapes that are not in ``lmap.catch_kinds`` (mapping them there would
# change CCN counting), but still need visiting for the swallowed-catch check.
_EH_EXTRA_KINDS = {
    "ruby": frozenset({"rescue_modifier"}),  # ``x = g rescue nil``
    "scala": frozenset({"catch_clause"}),  # holds one ``case_clause`` per handler
}


def _eh_scala_trivial(node: Node) -> bool:
    """A Scala arm body that does nothing: a comment, ``()``, or a block of those."""
    if node.type in _EH_TRIVIAL_STMT or node.type == "unit":
        return True
    return node.type == "block" and all(_eh_scala_trivial(c) for c in _eh_named(node))


def _eh_scala_catch_visit(clause: Node, hits: list[ErrorHandlingHit]) -> None:
    """One hit per ``case`` arm of a Scala ``catch`` whose body is ``()`` or empty."""
    for case_block in clause.children:
        if case_block.type != "case_block":
            continue
        for arm in case_block.children:
            if arm.type == "case_clause" and all(
                _eh_scala_trivial(b) for b in arm.children_by_field_name("body")
            ):
                hits.append(ErrorHandlingHit("swallowed_catch", arm.start_point[0] + 1))


def _eh_ruby_modifier_visit(node: Node, hits: list[ErrorHandlingHit]) -> None:
    """``x rescue nil`` swallows; ``x rescue default`` supplies a real fallback."""
    handler = node.child_by_field_name("handler")
    if handler is not None and handler.type == "nil":
        hits.append(ErrorHandlingHit("swallowed_catch", node.start_point[0] + 1))


def _eh_handler_comments(clause: Node, language: str, block: Node | None) -> list[str]:
    """Comments on a handler's catch line and inside its body."""
    if language == "dart":
        block = clause.next_named_sibling
    elif language == "ruby":
        block = clause.child_by_field_name("body")
    elif language == "swift":
        block = next((c for c in clause.children if c.type == "statements"), None)
    nodes = list(clause.children) + (list(block.children) if block is not None else [])
    return [_eh_text(c) for c in nodes if c.type in _EH_TRIVIAL_STMT and c.type != "pass_statement"]


def _eh_is_reason(comment: str) -> bool:
    """A comment that says why the error is dropped (``# If the method is
    somehow not hashable``), not a pragma, a to-do or a one-word label."""
    text = comment.strip().lstrip("#/*-! ").rstrip("*/ ").strip()
    return not _EH_NOT_A_REASON_RE.match(text) and (
        len(re.findall(r"\w+", text)) >= _EH_REASON_MIN_WORDS
    )


def _eh_swallow_explained(clause: Node, language: str, block: Node | None) -> bool:
    """An empty handler whose comment states why dropping the error is safe."""
    return any(_eh_is_reason(c) for c in _eh_handler_comments(clause, language, block))


def _eh_handler_is_empty(node: Node, language: str, block: Node | None) -> bool:
    lookup = _EH_EMPTY_HANDLER.get(language)
    if lookup is not None:
        return lookup(node)
    return block is not None and _eh_body_is_swallowed(block, language)


def _eh_body_ends_in_raise(block: Node | None, language: str) -> bool:
    """The handler's last real statement is a ``raise``: it cleans up or
    translates, then propagates, so nothing is swallowed however broad it is."""
    real = _eh_real_stmts(block, language) if block is not None else []
    return bool(real) and _eh_is_raise(real[-1])


def _eh_is_raise(stmt: Node) -> bool:
    if stmt.type == "expression_statement" and _eh_named(stmt):
        stmt = _eh_named(stmt)[0]  # PHP and Dart wrap ``throw`` in one
    return stmt.type in _EH_RAISE_KINDS


def _eh_may_leave(node: Node, lmap: LanguageNodeMap) -> bool:
    """*node* holds a ``return``, ``break`` or the like at any depth, outside
    the functions defined in it."""
    # A Kotlin lambda is not skipped: its ``return`` can leave the caller.
    nested = (lmap.function_kinds | lmap.lambda_kinds) - {"lambda_literal"}
    stack = _eh_named(node)
    while stack:
        cur = stack.pop()
        if cur.type in nested:
            continue
        if cur.type.startswith(_EH_LEAVES):
            return True
        # Kotlin's grammar reads its loop keywords as plain identifiers.
        if cur.type == "identifier" and cur.text in (b"break", b"continue"):
            return True
        stack += _eh_named(cur)
    return False


def _eh_python_empty_handlers(stmt: Node) -> bool:
    handlers = [child for child in stmt.named_children if child.type == "except_clause"]
    return bool(handlers) and all(
        _eh_handler_is_empty(h, "python", _eh_find_body_block(h)) for h in handlers
    )


def _eh_python_body_returns(body: Node | None) -> bool:
    if body is None:
        return False
    last = next((child for child in reversed(body.named_children) if child.type != "comment"), None)
    return last is not None and last.type == "return_statement"


def _eh_python_return_try(stmt: Node, lmap: LanguageNodeMap) -> bool:
    if stmt.has_error or not _eh_python_body_returns(stmt.child_by_field_name("body")):
        return False
    return _eh_python_empty_handlers(stmt) and not any(
        c.type == "else_clause" or (c.type == "finally_clause" and _eh_may_leave(c, lmap))
        for c in stmt.named_children
    )


def _eh_python_return_chains(block: Node, lmap: LanguageNodeMap) -> set[int]:
    """Collect consecutive return attempts ending in a raise once per enclosing block."""
    chains: set[int] = set()
    pending: list[int] = []
    for stmt in block.named_children:
        if stmt.type == "comment":
            continue
        if stmt.type == "try_statement" and _eh_python_return_try(stmt, lmap):
            pending.append(stmt.start_byte)
            continue
        if stmt.type == "raise_statement" and len(pending) >= 2:
            chains.update(pending)
        pending.clear()
    return chains


def _eh_in_python_return_chain(
    clause: Node, lmap: LanguageNodeMap, chains: dict[int, set[int]]
) -> bool:
    stmt = clause.parent
    if stmt is None or stmt.parent is None or stmt.parent.type not in _EH_SEQUENCE_KINDS:
        return False
    block = stmt.parent
    if block.id not in chains:
        chains[block.id] = _eh_python_return_chains(block, lmap)
    return stmt.start_byte in chains[block.id]


def _eh_falls_into_raise(clause: Node, language: str, lmap: LanguageNodeMap) -> bool:
    """The statement straight after the ``try`` raises, so an empty handler
    ends in that error. Only the next statement of the same block counts, and
    not when a ``finally`` may leave before it."""
    if language == "csharp":
        # Its ``#if`` lines are blanked before the parse, so a throw that may be
        # compiled out looks like any other.
        return False
    stmt = clause.parent
    if stmt is None or stmt.parent is None or stmt.parent.type not in _EH_SEQUENCE_KINDS:
        return False
    after = stmt.next_named_sibling
    while after is not None and _eh_is_trivial_stmt(after, language):
        after = after.next_named_sibling
    if after is None or not _eh_is_raise(after):
        return False
    return not any(c.type in _EH_FINALLY_KINDS and _eh_may_leave(c, lmap) for c in stmt.children)


def _eh_except_catch_all_name(clause: Node) -> tuple[bool, str | None]:
    """``(is_catch_all, leading_type_name)`` for a Python ``except`` clause.

    ``is_catch_all`` is True for bare ``except:`` and for a single leading
    ``Exception`` / ``BaseException`` identifier (with or without an ``as``
    binding). ``leading_type_name`` is that identifier's text, or ``None`` for
    truly bare ``except:``. A tuple of specific types, or any specific type,
    yields ``(False, None)`` — not a catch-all.
    """
    kids = [c for c in clause.children if c.type != "comment"]
    after = [c for c in kids if c.type not in ("except", ":") and c.type not in _EH_BLOCK_KINDS]
    if not after:
        return True, None  # bare ``except:``
    # ``except Exception as e:`` wraps the type in an ``as_pattern`` — unwrap to
    # the leading type identifier so the binding does not hide a catch-all.
    first = after[0]
    target = first
    if first.type == "as_pattern":
        named = [c for c in first.children if c.is_named]
        target = named[0] if named else first
    if target.type == "identifier" and _eh_text(target) in PY_CATCH_ALL:
        return True, _eh_text(target)
    return False, None


def _eh_is_bare_except(clause: Node) -> bool:
    """Python catch-all: ``except:`` / ``except Exception:`` / ``except BaseException:``."""
    return _eh_except_catch_all_name(clause)[0]


def _eh_catches_base(clause: Node) -> bool:
    """True only when the catch-all also catches ``BaseException`` subclasses.

    Bare ``except:`` and ``except BaseException:`` catch ``KeyboardInterrupt`` /
    ``SystemExit`` (both derive from ``BaseException``); ``except Exception:``
    provably cannot, so it is *broad* rather than truly catch-all.
    """
    is_catch_all, name = _eh_except_catch_all_name(clause)
    return is_catch_all and name != PY_CATCH_ALL[0]


def _eh_csharp_caught_types(clause: Node) -> list[Node]:
    decl = next((c for c in clause.children if c.type == "catch_declaration"), None)
    typ = decl.child_by_field_name("type") if decl is not None else None
    return [typ] if typ is not None else []


def _eh_caught_types(clause: Node, language: str) -> list[Node]:
    """The type nodes a Python ``except`` or C# ``catch`` clause names."""
    if language == "csharp":
        return _eh_csharp_caught_types(clause)
    types: list[Node] = []
    for node in _eh_named(clause):
        if node.type in _EH_BLOCK_KINDS or node.type == "comment":
            continue
        if node.type == "as_pattern" and _eh_named(node):
            node = _eh_named(node)[0]
        # ``(A, B)``, or the parenthesis-free ``except A, B:`` of Python 3.14.
        if node.type in ("tuple", "parenthesized_expression", "expression_list"):
            types += _eh_named(node)
        else:
            types.append(node)
    return types


def _eh_catches_only_expected(clause: Node, language: str) -> bool:
    """``except asyncio.CancelledError`` / ``except (ImportError, KeyError)`` /
    C# ``catch (OperationCanceledException)``."""
    names = _EXPECTED_TYPES.get(language)
    if names is None:
        return False
    types = _eh_caught_types(clause, language)
    return bool(types) and all(_eh_text(t).rsplit(".", 1)[-1] in names for t in types)


def _eh_docstring(func: Node) -> str:
    body = func.child_by_field_name("body")
    first = _eh_named(body)[0] if body is not None and _eh_named(body) else None
    if first is None or first.type != "expression_statement":
        return ""
    inner = _eh_named(first)
    return _eh_text(inner[0]) if inner and inner[0].type == "string" else ""


def _eh_comments_above(stmt: Node) -> list[str]:
    """The run of comments directly above *stmt*."""
    sib = stmt.prev_sibling
    if sib is None and stmt.parent is not None:
        # A comment opening a block parses as a sibling of that block.
        sib = stmt.parent.prev_sibling
    texts: list[str] = []
    while sib is not None and sib.type == "comment":
        texts.append(_eh_text(sib))
        sib = sib.prev_sibling
    return texts


def _eh_enclosing_docstring(node: Node) -> str:
    cur: Node | None = node
    while cur is not None and cur.type not in ("function_definition", "class_definition"):
        cur = cur.parent
    return _eh_docstring(cur) if cur is not None and cur.type == "function_definition" else ""


def _eh_fallback_doc_texts(clause: Node, block: Node | None) -> list[str]:
    """Python text that can document a handler's fallback: comments on the
    ``except`` line and in its body, comments directly above the ``try``, and
    the enclosing function's docstring."""
    nodes = list(clause.children) + (list(block.children) if block is not None else [])
    texts = [_eh_text(c) for c in nodes if c.type == "comment"]
    if clause.parent is not None:
        texts += _eh_comments_above(clause.parent)
    texts.append(_eh_enclosing_docstring(clause))
    return texts


def _eh_documented_fallback(clause: Node, block: Node | None) -> bool:
    """The handler ends in ``return`` and its fallback is documented."""
    real = _eh_real_stmts(block, "python") if block is not None else []
    if not real or real[-1].type != "return_statement":
        return False
    return any(_FALLBACK_DOC_RE.search(t) for t in _eh_fallback_doc_texts(clause, block))


def _eh_called_function(stmt: Node) -> Node | None:
    """The callee of a statement that is a bare call, else ``None``."""
    call = _eh_named(stmt)[0] if stmt.type == "expression_statement" and _eh_named(stmt) else None
    return (
        call.child_by_field_name("function") if call is not None and call.type == "call" else None
    )


def _eh_is_log_call(stmt: Node) -> bool:
    """``logger.exception(...)`` / ``self.log.warning(...)`` / ``warnings.warn(...)``."""
    fn = _eh_called_function(stmt)
    if fn is None or fn.type not in ("identifier", "attribute"):
        return False
    if fn.type == "identifier":
        return _eh_text(fn) == "warn"
    receiver = _eh_text(fn.child_by_field_name("object")).rsplit(".", 1)[-1]
    method = _eh_text(fn.child_by_field_name("attribute"))
    if receiver == "warnings":
        return method == "warn"
    return method in _PY_LOG_METHODS and bool(_PY_LOGGER_RE.search(receiver))


def _eh_logs(block: Node | None) -> bool:
    """The handler logs the failure at a visible level, so it is reported, not
    hidden; what it does next (continue, return a fallback) is its choice."""
    real = _eh_real_stmts(block, "python") if block is not None else []
    return any(_eh_is_log_call(s) for s in real)


def _eh_is_bare_exit(stmt: Node) -> bool:
    """``return`` / ``return None`` / ``continue`` / ``break``: leaving the
    handler with nothing in hand."""
    if stmt.type in ("continue_statement", "break_statement"):
        return True
    if stmt.type != "return_statement":
        return False
    value = _eh_named(stmt)
    return not value or value[0].type == "none"


def _eh_supplies_fallback(block: Node | None) -> bool:
    """The handler does work in place of the failed call (``tb = <fallback>``,
    ``return default``): the error is handled, only broadly."""
    real = _eh_real_stmts(block, "python") if block is not None else []
    return any(not (_eh_is_log_call(s) or _eh_is_bare_exit(s)) for s in real)


def _eh_broad_is_handled(clause: Node, block: Node | None) -> bool:
    """``except Exception`` that logs the failure or returns a documented fallback."""
    return _eh_logs(block) or _eh_documented_fallback(clause, block)


def _eh_rust_in_test(node: Node) -> bool:
    """True when *node* sits inside a Rust test item.

    ``.unwrap()`` / ``.expect()`` and the panic-family macros are the intended
    failure signal inside a test, not a smell. Walks the enclosing
    ``function_item`` / ``mod_item`` chain and checks each item's preceding
    ``attribute_item`` siblings for a test-runner or ``cfg(test)`` marker.
    """
    cur: Node | None = node.parent
    while cur is not None:
        if cur.type in ("function_item", "mod_item"):
            sib = cur.prev_sibling
            while sib is not None and sib.type in (
                "attribute_item",
                "line_comment",
                "block_comment",
            ):
                if sib.type == "attribute_item" and attr_is_test(_eh_text(sib)):
                    return True
                sib = sib.prev_sibling
        cur = cur.parent
    return False


def _eh_rust_in_main(node: Node) -> bool:
    """True when *node*'s nearest enclosing function is a crate's top-level
    ``fn main``: a panic there ends the program with its message, the same
    exit a returned error would give."""
    cur: Node | None = node.parent
    while cur is not None and cur.type != "function_item":
        cur = cur.parent
    if cur is None or cur.parent is None or cur.parent.type != "source_file":
        return False
    name = cur.child_by_field_name("name")
    return name is not None and _eh_text(name) == "main"


def _eh_rust_hit(node: Node) -> bool:
    """True when *node* is an unwrap/expect call or a panic-family macro."""
    if node.type == "call_expression":
        return rust_unwrap.method_call_parts(node)[0] in _RUST_UNWRAP_METHODS
    if node.type == "macro_invocation":
        mac = node.child_by_field_name("macro")
        return mac is not None and _eh_text(mac) in RUST_PANIC_MACROS
    return False


def _eh_rust_append(node: Node, hits: list[ErrorHandlingHit]) -> None:
    """Record a Rust hit unless it provably cannot panic, labelled with its idiom."""
    if node.type == "macro_invocation":
        kind = "panic_macro"
    elif rust_unwrap.cannot_panic(node):
        return
    else:
        kind = "unsafe_unwrap"
    hits.append(ErrorHandlingHit(kind, rust_unwrap.anchor_line(node), rust_unwrap.idiom(node)))


def _eh_go_cond_is_err_check(cond_text: str) -> bool:
    t = cond_text.replace(" ", "")
    return "err!=nil" in t or "err==nil" in t


def _eh_go_hit(node: Node) -> bool:
    """Go: empty ``if err != nil {}`` or blank-identifier discard of a call."""
    if node.type == "if_statement":
        cond = node.child_by_field_name("condition")
        cons = node.child_by_field_name("consequence")
        return (
            cond is not None
            and cons is not None
            and _eh_go_cond_is_err_check(_eh_text(cond))
            and len(_eh_named(cons)) == 0
        )
    if node.type in ("short_var_declaration", "assignment_statement"):
        return _eh_go_discard_hit(node)
    return False


def _eh_go_is_blank(node: Node) -> bool:
    return node.type == "blank_identifier" or _eh_text(node) == "_"


def _eh_go_discard_hit(node: Node) -> bool:
    """Multi-return discard: two or more LHS targets, a call on the RHS, blank
    in the trailing (error) slot, and not one of the deliberate discards."""
    left = node.child_by_field_name("left")
    right = node.child_by_field_name("right")
    if left is None or right is None:
        return False
    left_kids = _eh_named(left)
    # Only the LAST LHS target is Go's conventional error slot. A leading or
    # middle ``_`` discards a value, not the error (``_, err := f()`` keeps
    # the error), so it is not an error-swallow.
    if len(left_kids) < 2 or not _eh_go_is_blank(left_kids[-1]):
        return False
    call = next((c for c in _eh_named(right) if c.type == "call_expression"), None)
    if call is None:
        return False
    return not _eh_go_deliberate_discard(call, all(_eh_go_is_blank(k) for k in left_kids))


def _eh_go_deliberate_discard(call: Node, all_blank: bool) -> bool:
    """A discarded error the call's contract makes safe to drop.

    ``strconv`` parsers return the zero value on failure, and code that drops
    their error takes that zero as its default (``n, _ := strconv.Atoi(s)``).
    ``_, _ = w.Write(b)`` blanks every result of a write on purpose: a
    ``strings.Builder`` or ``bytes.Buffer`` never fails, and a buffered or
    response writer reports its error at ``Flush``/``Close``. A write whose
    byte count is kept (``n, _ := conn.Write(b)``) stays a finding.
    ``strings.Cut``, ``bytes.Cut`` and their prefix/suffix forms, and
    ``runtime.Caller``, end in a bool, not an error, so there is no error to drop.
    """
    fn = call.child_by_field_name("function")
    if fn is None or fn.type != "selector_expression":
        return False
    receiver = _eh_text(fn.child_by_field_name("operand"))
    method = _eh_text(fn.child_by_field_name("field"))
    if receiver == "strconv":
        return method in _GO_STRCONV_PARSERS
    if receiver in _GO_NON_ERROR_LAST and method in _GO_NON_ERROR_LAST[receiver]:
        return True
    if not all_blank:
        return False
    if receiver in _GO_WRITE_FUNCS:
        return method in _GO_WRITE_FUNCS[receiver]
    return method in _GO_WRITER_METHODS


def _eh_java_try_ends_in_fail(catch_clause: Node, language: str) -> bool:
    """True when the enclosing Java or Apex try block's last real statement is a
    ``fail(...)`` call, or Apex's ``System.assert(false, ...)``: the test expects
    the throw, and the empty catch is where it lands."""
    parent = catch_clause.parent
    if parent is None or parent.type not in ("try_statement", "try_with_resources_statement"):
        return False
    try_body = parent.child_by_field_name("body")
    if try_body is None:
        return False
    real = _eh_real_stmts(try_body, language)
    if not real:
        return False
    last = real[-1]
    if last.type != "expression_statement":
        return False
    inv = last.child_by_field_name("expression") or (
        _eh_named(last)[0] if _eh_named(last) else None
    )
    if inv is None or inv.type != "method_invocation":
        return False
    name_node = inv.child_by_field_name("name")
    if name_node is None:
        return False
    if language == "apex":
        return _eh_apex_expects_throw(inv, _eh_text(name_node).lower())
    return _eh_text(name_node) == "fail"


def _eh_apex_expects_throw(inv: Node, name: str) -> bool:
    """``Assert.fail(...)`` or ``System.assert(false, ...)``, any case."""
    if name == "fail":
        return True
    args = inv.child_by_field_name("arguments")
    first = _eh_named(args)[0] if args is not None and _eh_named(args) else None
    return name == "assert" and first is not None and _eh_text(first).lower() == "false"


# The node types ``_eh_rust_hit`` / ``_eh_go_hit`` can fire on.
_EH_RUST_KINDS = frozenset({"call_expression", "macro_invocation"})
_EH_GO_KINDS = frozenset({"if_statement", "short_var_declaration", "assignment_statement"})

_NOQA_RE = re.compile(r"#\s*noqa(?::\s*([A-Za-z0-9,\s]+))?", re.IGNORECASE)


def _eh_noqa_codes(clause: Node) -> set[str] | None:
    """Return uppercase noqa codes on the except clause line, or None if absent.

    Returns an empty set `set()` for blanket `# noqa`.
    Only trailing comments on the except clause line (before the block) count.
    """
    start_row = clause.start_point[0]
    for child in clause.children:
        if child.type == "comment" and child.start_point[0] == start_row:
            text = _eh_text(child).strip()
            m = _NOQA_RE.search(text)
            if m:
                codes_raw = m.group(1)
                if codes_raw is None or not codes_raw.strip():
                    return set()
                return {c.upper() for c in re.split(r"[,\s]+", codes_raw.strip()) if c}
    return None


def _eh_node_kinds(language: str, lmap: LanguageNodeMap) -> frozenset[str]:
    """Every node type ``_eh_visit`` can emit a hit on, so the shared file scan
    skips the call for every other node."""
    kinds = set(lmap.catch_kinds) | _EH_EXTRA_KINDS.get(language, frozenset())
    if language == "rust":
        kinds |= _EH_RUST_KINDS
    elif language == "go":
        kinds |= _EH_GO_KINDS
    return frozenset(kinds)


def _eh_swallow_allowed(noqa_codes: set[str] | None) -> bool:
    """Whether the clause's noqa codes leave a swallowed catch reportable."""
    return noqa_codes is None or (len(noqa_codes) > 0 and "S110" not in noqa_codes)


def _eh_broad_except_hit(
    node: Node, block: Node | None, noqa_codes: set[str] | None
) -> ErrorHandlingHit | None:
    """The bare/broad except hit for a Python clause that does not re-raise,
    unless its noqa codes suppress that kind or, for ``except Exception``, the
    fallback it returns is documented or the handler logs the failure."""
    # ``except:`` / ``except BaseException:`` also swallow
    # KeyboardInterrupt & SystemExit; ``except Exception:`` cannot.
    is_base = _eh_catches_base(node)
    kind = "bare_except" if is_base else "broad_except"
    suppress = noqa_codes is not None and (
        len(noqa_codes) == 0
        or (kind == "broad_except" and "BLE001" in noqa_codes)
        or (kind == "bare_except" and bool(noqa_codes & {"BLE001", "E722"}))
    )
    if suppress or (kind == "broad_except" and _eh_broad_is_handled(node, block)):
        return None
    # A deliberate broad catch stays listed but is no "handle the error" work.
    idiom = None
    if kind == "broad_except":
        if _eh_supplies_fallback(block):
            idiom = "fallback"
        elif _eh_swallow_explained(node, "python", block):
            idiom = "explained"
    return ErrorHandlingHit(kind, node.start_point[0] + 1, idiom)


def _eh_swallow_expected(node: Node, language: str, block: Node | None) -> bool:
    """An empty handler that is the intended landing spot: a Java/Apex test's
    expected throw, a caught cancellation or other expected outcome, or one
    whose comment says why the error is dropped."""
    if _eh_swallow_explained(node, language, block):
        return True
    if language in ("java", "apex"):
        return _eh_java_try_ends_in_fail(node, language)
    return _eh_catches_only_expected(node, language)


def _eh_catch_visit(
    node: Node,
    language: str,
    lmap: LanguageNodeMap,
    hits: list[ErrorHandlingHit],
    chains: dict[int, set[int]],
) -> None:
    """Append the swallowed-catch and bare/broad-except hits of one catch clause."""
    noqa_codes = _eh_noqa_codes(node) if language == "python" else None
    block = _eh_find_body_block(node)
    if _eh_handler_is_empty(node, language, block):
        fallback = language == "python" and _eh_in_python_return_chain(node, lmap, chains)
        if not fallback and _eh_falls_into_raise(node, language, lmap):
            return
        if (
            not fallback
            and _eh_swallow_allowed(noqa_codes)
            and not _eh_swallow_expected(node, language, block)
        ):
            hits.append(ErrorHandlingHit("swallowed_catch", node.start_point[0] + 1))
    if (
        language == "python"
        and _eh_is_bare_except(node)
        and not _eh_body_ends_in_raise(block, language)
    ):
        hit = _eh_broad_except_hit(node, block, noqa_codes)
        if hit is not None:
            hits.append(hit)


def _eh_visit(
    node: Node,
    language: str,
    lmap: LanguageNodeMap,
    hits: list[ErrorHandlingHit],
    chains: dict[int, set[int]],
) -> None:
    """Append the error-handling anti-pattern at *node*, if it is one.

    Called by ``file_scan`` for each node anywhere in the file (module-level
    code too: anti-patterns are not confined to function bodies), which sorts
    the hits by line. Catch-clause shapes reuse the ``LanguageNodeMap`` catch
    kinds (Python ``except_clause``; JS/TS/Java/C++/C# ``catch_clause``; Kotlin
    ``catch_block``; Ruby ``rescue``; Swift ``catch_block``; Dart
    ``catch_clause``), plus the shapes that bypass ``catch_kinds`` (Ruby
    ``rescue_modifier``, Scala ``catch_clause``); Rust and Go have no catch
    nodes and use their own recognizers.
    """
    catch_kinds = lmap.catch_kinds
    # ``is_named``: tree-sitter-ruby also emits an anonymous ``rescue`` keyword
    # token whose type equals the clause's, which would be visited twice.
    if catch_kinds and node.type in catch_kinds and node.is_named:
        _eh_catch_visit(node, language, lmap, hits, chains)
    elif language == "ruby" and node.type == "rescue_modifier":
        _eh_ruby_modifier_visit(node, hits)
    elif language == "scala" and node.type == "catch_clause":
        _eh_scala_catch_visit(node, hits)
    elif language == "rust" and _eh_rust_hit(node):
        # A panic-family macro aborts unconditionally; unwrap/expect converts
        # a Result/Option into a panic. Different claims → different kinds.
        # ``.unwrap()`` inside a ``#[test]`` is the intended failure signal.
        if not (_eh_rust_in_test(node) or _eh_rust_in_main(node)):
            _eh_rust_append(node, hits)
    elif language == "go" and _eh_go_hit(node):
        hits.append(ErrorHandlingHit("go_swallow", node.start_point[0] + 1))
