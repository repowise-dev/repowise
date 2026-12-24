"""Byte-preserving Luau source sanitizer for ``tree-sitter-luau`` 1.2.x grammar gaps.

Neutralizes Luau 0.600+ / 0.665+ function attributes (``@native``, ``@checked``,
``@deprecated``, ``@[deprecated { use = "bar" }]``), generic function types
(``= <T>(x: T) -> T``, ``-> <T>(x: T) -> T``, ``Connect: <U>(...) -> ()``),
default type parameters (``<T, E = string>``), nested/indexer/compound
``typeof(...)`` in type positions (``[typeof(X)]: Y``, ``typeof(a) | nil``),
and ``[export] type function ... end`` blocks. Every edit preserves exact byte
length and every ``\r``/``\n`` position so byte offsets in ``original_source``
align identically with the parsed CST.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

_NOT_LINE_BREAK_RE = re.compile(rb"[^\r\n]")

_LUAU_KEYWORDS = frozenset(
    {
        b"and", b"break", b"do", b"else", b"elseif", b"end", b"false",
        b"for", b"function", b"if", b"in", b"local", b"nil", b"not", b"or",
        b"repeat", b"return", b"then", b"true", b"until", b"while",
    }
)
_LUAU_EXPR_PREFIX_TOKENS = frozenset(
    {
        b"=", b"return", b"(", b"[", b"{", b",", b"+", b"-", b"*", b"/", b"//",
        b"%", b"^", b"..", b"==", b"~=", b"<", b"<=", b">", b">=", b"and",
        b"or", b"not", b"#", b"::", b"+=", b"-=", b"*=", b"/=", b"//=", b"%=",
        b"^=", b"..=", b"->", b":",
    }
)
_LUAU_TWO_CHAR_OPS = (
    b"::", b"->", b"..", b"//", b"==", b"~=", b"<=", b">=",
    b"+=", b"-=", b"*=", b"/=", b"%=", b"^=",
)
_LUAU_THREE_CHAR_OPS = (b"//=", b"..=")
_LUAU_TYPE_STMT_PREV_BLOCKED = frozenset({b".", b":", b"local", b"return", b"=", b"(", b","})
_LUAU_WS = b" \t\r\n"
_OPEN_BRACKETS = (ord("("), ord("{"), ord("["))
_CLOSE_BRACKETS = (ord(")"), ord("}"), ord("]"))
_BRACE_DELTA: dict[int, int] = {ord("{"): 1, ord("}"): -1}
_TYPE_INFIX_IN_GROUP = (ord(","), ord(";"), ord(":"), ord("="))
_IDENT_START_BYTES = frozenset(range(65, 91)) | frozenset(range(97, 123)) | {95}
_IDENT_CONT_BYTES = _IDENT_START_BYTES | frozenset(range(48, 58))


@dataclass
class _ScanBuf:
    """Mutable span accumulator over one raw Luau byte buffer."""

    source: bytes
    blank_spans: list[tuple[int, int]] = field(default_factory=list)
    typeof_spans: list[tuple[int, int]] = field(default_factory=list)


@dataclass
class _TypeExpr:
    """Cursor state while scanning one Luau type expression up to ``end``."""

    end: int
    is_top_rhs: bool
    depth: int = 0
    expect_atom: bool = True
    seen_infix: bool = False


@dataclass
class _TypeFnWalk:
    """Block-depth tracker while finding the ``end`` of a ``type function``."""

    depth: int = 1
    prev_tok: bytes = b")"
    if_stack: list[bool] = field(default_factory=list)


@dataclass
class _DefaultParamScan:
    """Depth and ``=`` position while blanking ``<T, E = Default>`` headers."""

    angle: int = 0
    paren: int = 0
    eq_start: int = -1


def _is_ident_start(b: int) -> bool:
    return b in _IDENT_START_BYTES


def _is_ident_cont(b: int) -> bool:
    return b in _IDENT_CONT_BYTES


def _clamp_limit(source: bytes, limit: int | None) -> int:
    return len(source) if limit is None else min(limit, len(source))


def _byte_at(source: bytes, pos: int, limit: int) -> int:
    return source[pos] if pos < limit else -1


def _long_bracket_eq_end(source: bytes, pos: int) -> int:
    n = len(source)
    if _byte_at(source, pos, n) != ord("["):
        return -1
    j = pos + 1
    while _byte_at(source, j, n) == ord("="):
        j += 1
    return j if _byte_at(source, j, n) == ord("[") else -1


def _luau_long_bracket_end(source: bytes, pos: int) -> int:
    """Return index after ``[=*[...]=*]`` starting at *pos*, or -1 if not one."""
    j = _long_bracket_eq_end(source, pos)
    if j < 0:
        return -1
    closing = b"]" + b"=" * (j - pos - 1) + b"]"
    hit = source.find(closing, j + 1)
    return len(source) if hit < 0 else hit + len(closing)


def _step_quoted_byte(source: bytes, i: int, quote: int) -> tuple[int, bool]:
    b = source[i]
    if b == ord("\\"):
        return i + 2, False
    if b == quote:
        return i + 1, True
    if b in (10, 13):
        return i, True
    return i + 1, False


def _luau_quoted_end(source: bytes, pos: int) -> int:
    """Return index after ``"..."`` or ``'...'`` starting at *pos*."""
    quote = source[pos]
    i = pos + 1
    n = len(source)
    while i < n:
        i, done = _step_quoted_byte(source, i, quote)
        if done:
            return i
    return n


def _step_interp_brace(b: int, depth: int) -> int:
    if b == ord("{"):
        return depth + 1
    return depth - 1 if b == ord("}") else depth


def _luau_interp_expr_end(source: bytes, pos: int) -> int:
    """Return index after ``{expr}`` inside a Luau backtick string."""
    i = pos
    n = len(source)
    depth = 1
    while i < n and depth > 0:
        skipped = _luau_skip_noncode(source, i)
        if skipped >= 0:
            i = skipped
        else:
            depth = _step_interp_brace(source[i], depth)
            i += 1
    return i


def _step_backtick_byte(source: bytes, i: int) -> tuple[int, bool]:
    b = source[i]
    if b == ord("\\"):
        return i + 2, False
    if b == ord("`"):
        return i + 1, True
    if b == ord("{"):
        return _luau_interp_expr_end(source, i + 1), False
    return i + 1, False


def _luau_backtick_end(source: bytes, pos: int) -> int:
    """Return index after `` `...` `` interpolated string starting at *pos*."""
    i = pos + 1
    n = len(source)
    while i < n:
        i, done = _step_backtick_byte(source, i)
        if done:
            return i
    return n


def _luau_comment_end(source: bytes, pos: int) -> int:
    lb = _luau_long_bracket_end(source, pos + 2)
    if lb >= 0:
        return lb
    j = pos + 2
    n = len(source)
    while j < n and source[j] not in (10, 13):
        j += 1
    return j


def _luau_literal_end(source: bytes, pos: int) -> int:
    b = source[pos]
    if b == ord("["):
        return _luau_long_bracket_end(source, pos)
    if b in (ord('"'), ord("'")):
        return _luau_quoted_end(source, pos)
    return _luau_backtick_end(source, pos) if b == ord("`") else -1


def _luau_skip_noncode(source: bytes, pos: int) -> int:
    """If *pos* starts a Luau comment or string literal, return its end index; else -1."""
    if pos >= len(source):
        return -1
    if source[pos : pos + 2] == b"--":
        return _luau_comment_end(source, pos)
    return _luau_literal_end(source, pos)


def _step_ws_or_comment(source: bytes, i: int, end: int) -> int:
    if source[i] in _LUAU_WS:
        return i + 1
    if source[i : i + 2] == b"--":
        skipped = _luau_skip_noncode(source, i)
        return min(skipped, end) if skipped > i else i + 2
    return -1


def _luau_skip_ws_and_comments(source: bytes, pos: int, limit: int | None = None) -> int:
    """Advance *pos* past Luau whitespace and comments up to *limit*."""
    end = len(source) if limit is None else min(limit, len(source))
    i = pos
    while i < end:
        nxt = _step_ws_or_comment(source, i, end)
        if nxt < 0:
            break
        i = nxt
    return i


def _luau_word_at(source: bytes, pos: int, limit: int | None = None) -> tuple[bytes, int]:
    """Read an identifier/keyword starting at *pos*, returning ``(word, end)``."""
    end = _clamp_limit(source, limit)
    if not _is_ident_start(_byte_at(source, pos, end)):
        return b"", pos
    j = pos + 1
    while _is_ident_cont(_byte_at(source, j, end)):
        j += 1
    return source[pos:j], j


def _match_multi_op(source: bytes, pos: int, end: int, ops: tuple[bytes, ...]) -> bytes:
    width = len(ops[0])
    if pos + width > end:
        return b""
    chunk = source[pos : pos + width]
    return chunk if chunk in ops else b""


def _luau_punct_at(source: bytes, pos: int, limit: int | None = None) -> tuple[bytes, int]:
    """Read a Luau multi- or single-character operator token at *pos*."""
    end = len(source) if limit is None else min(limit, len(source))
    op = _match_multi_op(source, pos, end, _LUAU_THREE_CHAR_OPS) or _match_multi_op(
        source, pos, end, _LUAU_TWO_CHAR_OPS
    )
    if op:
        return op, pos + len(op)
    return source[pos : pos + 1], pos + 1


def _step_bracket_depth(b: int, pair: tuple[int, int], depth: int) -> int:
    if b == pair[0]:
        return depth + 1
    return depth - 1 if b == pair[1] else depth


def _luau_close_pair(
    source: bytes, open_pos: int, pair: tuple[int, int], end: int
) -> int:
    depth = 0
    i = open_pos
    while i < end:
        skipped = _luau_skip_noncode(source, i)
        if skipped >= 0:
            i = min(skipped, end)
        else:
            depth = _step_bracket_depth(source[i], pair, depth)
            if depth == 0:
                return i
            i += 1
    return -1


def _luau_close_paren(source: bytes, open_pos: int, limit: int | None = None) -> int:
    end = len(source) if limit is None else min(limit, len(source))
    return _luau_close_pair(source, open_pos, (ord("("), ord(")")), end)


def _luau_close_square(source: bytes, open_pos: int) -> int:
    return _luau_close_pair(source, open_pos, (ord("["), ord("]")), len(source))


def _is_closing_gt(source: bytes, i: int, open_pos: int) -> bool:
    return source[i] == ord(">") and (i == open_pos or source[i - 1] != ord("-"))


def _step_angle_brace(b: int, brace_depth: int) -> tuple[int, bool]:
    new_depth = max(0, brace_depth + _BRACE_DELTA.get(b, 0))
    return new_depth, (b == ord(";") and new_depth == 0)


def _step_angle_char(
    source: bytes, i: int, open_pos: int, depths: tuple[int, int]
) -> tuple[int, int]:
    depth, brace_depth = depths
    b = source[i]
    brace_depth, aborted = _step_angle_brace(b, brace_depth)
    if aborted:
        return -1, brace_depth
    if b == ord("<"):
        return depth + 1, brace_depth
    if _is_closing_gt(source, i, open_pos):
        return depth - 1, brace_depth
    return depth, brace_depth


def _next_angle_state(
    source: bytes, bounds: tuple[int, int, int], depths: tuple[int, int]
) -> tuple[int, tuple[int, int]]:
    i, open_pos, end = bounds
    skipped = _luau_skip_noncode(source, i)
    if skipped >= 0:
        return min(skipped, end), depths
    return i + 1, _step_angle_char(source, i, open_pos, depths)


def _luau_close_angle(source: bytes, open_pos: int, limit: int | None = None) -> int:
    """Balanced scan for ``>`` matching ``<`` at *open_pos*, ignoring ``->`` arrows."""
    end = _clamp_limit(source, limit)
    depths = (1, 0)
    i = open_pos + 1
    while i < end and depths[0] > 0:
        prev_i = i
        i, depths = _next_angle_state(source, (i, open_pos, end), depths)
        if depths[0] == 0:
            return prev_i
    return -1


def _skip_optional_angle(source: bytes, p: int) -> int:
    if _byte_at(source, p, len(source)) != ord("<"):
        return p
    gt = _luau_close_angle(source, p)
    return _luau_skip_ws_and_comments(source, gt + 1) if gt >= 0 else p


def _skip_optional_paren(source: bytes, p: int) -> int:
    if _byte_at(source, p, len(source)) != ord("("):
        return p
    close = _luau_close_paren(source, p)
    return close + 1 if close >= 0 else p


def _luau_advance_type_fn_sig(source: bytes, pos: int) -> int:
    """Advance past ``Name [<...>] (...)`` of a ``type function`` signature."""
    word, end = _luau_word_at(source, pos)
    p = _luau_skip_ws_and_comments(source, end) if word else pos
    return _skip_optional_paren(source, _skip_optional_angle(source, p))


def _is_in_expr_then(walk: _TypeFnWalk) -> bool:
    if not walk.if_stack or walk.if_stack[-1]:
        return False
    return walk.prev_tok == b"then"


def _handle_type_fn_if(walk: _TypeFnWalk) -> None:
    is_stmt = walk.prev_tok not in _LUAU_EXPR_PREFIX_TOKENS and not _is_in_expr_then(walk)
    walk.if_stack.append(is_stmt)
    if is_stmt:
        walk.depth += 1


def _handle_type_fn_else(walk: _TypeFnWalk) -> None:
    if walk.if_stack and not walk.if_stack[-1]:
        walk.if_stack.pop()


def _handle_type_fn_open(word: bytes, walk: _TypeFnWalk) -> None:
    if word in (b"function", b"do"):
        walk.depth += 1
    elif word == b"if":
        _handle_type_fn_if(walk)
    elif word == b"else":
        _handle_type_fn_else(walk)


def _handle_type_fn_end(walk: _TypeFnWalk) -> bool:
    if walk.if_stack and walk.if_stack[-1]:
        walk.if_stack.pop()
    walk.depth -= 1
    return walk.depth == 0


def _luau_step_type_fn_word(word: bytes, walk: _TypeFnWalk) -> bool:
    """Update block depth for one keyword inside ``type function``; True at closing ``end``."""
    if walk.prev_tok in (b".", b":"):
        return False
    if word == b"end":
        return _handle_type_fn_end(walk)
    _handle_type_fn_open(word, walk)
    return False


def _step_type_fn_token(source: bytes, i: int, walk: _TypeFnWalk) -> tuple[int, bool]:
    word, end = _luau_word_at(source, i)
    if word:
        done = _luau_step_type_fn_word(word, walk)
        walk.prev_tok = word
        return end, done
    walk.prev_tok, nxt = _luau_punct_at(source, i)
    return nxt, False


def _advance_noncode_or_ws(source: bytes, i: int, limit: int) -> int:
    skipped = _luau_skip_noncode(source, i)
    if skipped >= 0:
        return min(skipped, limit)
    return i + 1 if source[i] in _LUAU_WS else -1


def _luau_type_fn_end(source: bytes, sig_start: int) -> int:
    """Find the ``end`` closing a ``[export] type function`` block."""
    n = len(source)
    i = _luau_advance_type_fn_sig(source, sig_start)
    walk = _TypeFnWalk()
    while i < n:
        jumped = _advance_noncode_or_ws(source, i, n)
        if jumped >= 0:
            i = jumped
        else:
            i, done = _step_type_fn_token(source, i, walk)
            if done:
                return i
    return n


def _resolve_type_kw_end(source: bytes, word: bytes, end: int) -> int | None:
    if word != b"export":
        return end
    p = _luau_skip_ws_and_comments(source, end)
    w2, type_end = _luau_word_at(source, p)
    return type_end if w2 == b"type" else None


def _has_type_fn_name_or_params(source: bytes, sig_start: int) -> bool:
    w4, _ = _luau_word_at(source, sig_start)
    return bool(w4) or (sig_start < len(source) and source[sig_start] == ord("("))


def _luau_match_type_fn_header(source: bytes, word: bytes, end: int) -> int | None:
    """Return signature start after ``[export] type function``, or None."""
    type_end = _resolve_type_kw_end(source, word, end)
    if type_end is None:
        return None
    w3, fn_end = _luau_word_at(source, _luau_skip_ws_and_comments(source, type_end))
    if w3 != b"function":
        return None
    sig_start = _luau_skip_ws_and_comments(source, fn_end)
    return sig_start if _has_type_fn_name_or_params(source, sig_start) else None


def _luau_try_type_fn_span(
    source: bytes, word: bytes, end: int, prev_tok: bytes
) -> int | None:
    """Return closing offset if *word* opens ``[export] type function ... end``, else None."""
    if word not in (b"export", b"type") or prev_tok in (b".", b":"):
        return None
    sig_start = _luau_match_type_fn_header(source, word, end)
    return _luau_type_fn_end(source, sig_start) if sig_start is not None else None


def _consume_bracket_attr(
    source: bytes, pos: int, spans: list[tuple[int, int]]
) -> int | None:
    if _byte_at(source, pos + 1, len(source)) != ord("["):
        return None
    close = _luau_close_square(source, pos + 1)
    if close < 0:
        return None
    spans.append((pos, close + 1))
    return close + 1


def _luau_consume_attr(source: bytes, pos: int, spans: list[tuple[int, int]]) -> int:
    """Record an ``@attr`` or ``@[...]`` span starting at *pos* and return its end."""
    bracket_end = _consume_bracket_attr(source, pos, spans)
    if bracket_end is not None:
        return bracket_end
    _, end = _luau_word_at(source, pos + 1)
    if end > pos + 1:
        spans.append((pos, end))
        return end
    return pos + 1


def _step_attr_or_type_fn(
    source: bytes, i: int, prev_tok: bytes, spans: list[tuple[int, int]]
) -> tuple[int, bytes]:
    if source[i] == ord("@"):
        return _luau_consume_attr(source, i, spans), b""
    word, end = _luau_word_at(source, i)
    if not word:
        tok, nxt = _luau_punct_at(source, i)
        return nxt, tok
    fn_end = _luau_try_type_fn_span(source, word, end, prev_tok)
    if fn_end is not None:
        spans.append((i, fn_end))
        return fn_end, b"end"
    return end, word


def _luau_collect_type_fn_and_attr_spans(source: bytes) -> list[tuple[int, int]]:
    """Collect blank spans for ``@`` attributes and ``[export] type function ... end`` blocks."""
    spans: list[tuple[int, int]] = []
    i = 0
    n = len(source)
    prev_tok = b""
    while i < n:
        jumped = _advance_noncode_or_ws(source, i, n)
        if jumped >= 0:
            i = jumped
        else:
            i, prev_tok = _step_attr_or_type_fn(source, i, prev_tok, spans)
    return spans


def _update_default_param_paren(b: int, state: _DefaultParamScan) -> bool:
    if b in _OPEN_BRACKETS:
        state.paren += 1
        return True
    if b in _CLOSE_BRACKETS and state.paren > 0:
        state.paren -= 1
        return True
    return False


def _is_closing_param_angle(source: bytes, i: int, angle_depth: int) -> bool:
    return angle_depth > 0 and _is_closing_gt(source, i, 0)


def _update_default_param_depths(source: bytes, i: int, state: _DefaultParamScan) -> None:
    b = source[i]
    if _update_default_param_paren(b, state):
        return
    if b == ord("<"):
        state.angle += 1
    elif _is_closing_param_angle(source, i, state.angle):
        state.angle -= 1


def _can_start_default_eq(source: bytes, i: int, state: _DefaultParamScan) -> bool:
    if state.eq_start >= 0:
        return False
    return source[i] == ord("=") and source[i : i + 2] != b"=="


def _flush_default_eq(
    b: int, i: int, state: _DefaultParamScan, spans: list[tuple[int, int]]
) -> None:
    if b == ord(",") and state.eq_start >= 0:
        spans.append((state.eq_start, i))
        state.eq_start = -1


def _record_default_param_eq(
    source: bytes, i: int, state: _DefaultParamScan, spans: list[tuple[int, int]]
) -> None:
    if (state.angle, state.paren) != (0, 0):
        return
    if _can_start_default_eq(source, i, state):
        state.eq_start = i
    else:
        _flush_default_eq(source[i], i, state, spans)


def _luau_blank_default_type_params(
    buf: _ScanBuf, bounds: tuple[int, int]
) -> None:
    """Blank ``= DefaultType`` inside a type declaration's ``<T, E = string>`` header."""
    lt_pos, gt_pos = bounds
    state = _DefaultParamScan()
    i = lt_pos + 1
    while i < gt_pos:
        skipped = _luau_skip_noncode(buf.source, i)
        if skipped >= 0:
            i = min(skipped, gt_pos)
        else:
            _update_default_param_depths(buf.source, i, state)
            _record_default_param_eq(buf.source, i, state, buf.blank_spans)
            i += 1
    if state.eq_start >= 0:
        buf.blank_spans.append((state.eq_start, gt_pos))


def _is_clean_typeof_tail(source: bytes, nxt: int, limit: int) -> bool:
    if nxt >= limit:
        return True
    if source[nxt : nxt + 2] == b"->":
        return False
    return source[nxt : nxt + 1] not in (b"|", b"&", b".", b"<")


def _luau_is_sole_top_typeof(buf: _ScanBuf, close_paren: int, expr: _TypeExpr) -> bool:
    """True when ``typeof(...)`` is the entire RHS of ``type Name = typeof(...)``."""
    if not expr.is_top_rhs or expr.depth > 0 or expr.seen_infix:
        return False
    nxt = _luau_skip_ws_and_comments(buf.source, close_paren + 1, expr.end)
    return _is_clean_typeof_tail(buf.source, nxt, expr.end)


def _is_generic_fn_head(buf: _ScanBuf, after_gt: int, expr: _TypeExpr) -> bool:
    return expr.expect_atom and _byte_at(buf.source, after_gt, expr.end) == ord("(")


def _luau_handle_angle_in_type(buf: _ScanBuf, pos: int, expr: _TypeExpr) -> int | None:
    """Process ``<...>`` in a type expression; return resume offset or None."""
    gt = _luau_close_angle(buf.source, pos, expr.end)
    if gt < 0:
        return None
    after_gt = _luau_skip_ws_and_comments(buf.source, gt + 1, expr.end)
    if _is_generic_fn_head(buf, after_gt, expr):
        buf.blank_spans.append((pos, gt + 1))
        expr.expect_atom = True
        return after_gt
    _luau_scan_type_expr(buf, pos + 1, _TypeExpr(end=gt, is_top_rhs=False))
    expr.expect_atom = False
    return gt + 1


def _luau_handle_typeof_in_type(
    buf: _ScanBuf, span: tuple[int, int], expr: _TypeExpr
) -> int | None:
    """Process ``typeof(...)`` in a type expression; return resume offset or None."""
    pos, wend = span
    p = _luau_skip_ws_and_comments(buf.source, wend, expr.end)
    if _byte_at(buf.source, p, expr.end) != ord("("):
        return None
    close = _luau_close_paren(buf.source, p, expr.end)
    if close < 0:
        return None
    if _luau_is_sole_top_typeof(buf, close, expr):
        _luau_scan_code_range(buf, (p + 1, close))
    else:
        buf.typeof_spans.append((pos, close + 1))
    return close + 1


def _step_type_group_open_close(b: int, i: int, expr: _TypeExpr) -> tuple[int, bool] | None:
    if b in _OPEN_BRACKETS:
        expr.depth += 1
        expr.expect_atom = True
        return i + 1, False
    if b not in _CLOSE_BRACKETS:
        return None
    if expr.depth == 0:
        return i, True
    expr.depth -= 1
    expr.expect_atom = False
    return i + 1, False


def _infix_type_op_width(source: bytes, i: int) -> int:
    if source[i : i + 2] == b"->":
        return 2
    return 1 if source[i] in (ord("|"), ord("&")) else 0


def _dot_type_width(source: bytes, i: int) -> int:
    return 3 if source[i : i + 3] == b"..." else 1


def _step_type_operator(source: bytes, i: int, expr: _TypeExpr) -> int | None:
    infix_w = _infix_type_op_width(source, i)
    if infix_w:
        expr.seen_infix = True
        expr.expect_atom = True
        return i + infix_w
    if source[i] == ord("."):
        expr.expect_atom = True
        return i + _dot_type_width(source, i)
    if source[i] == ord("?"):
        expr.expect_atom = False
        return i + 1
    return None


def _step_type_inner_sep(source: bytes, i: int, expr: _TypeExpr) -> int | None:
    if expr.depth <= 0:
        return None
    if source[i : i + 2] == b"::":
        expr.expect_atom = True
        return i + 2
    if source[i] in _TYPE_INFIX_IN_GROUP:
        expr.expect_atom = True
        return i + 1
    return None


def _should_stop_type_expr(expr: _TypeExpr) -> bool:
    return expr.depth == 0 and not expr.expect_atom


def _luau_step_type_punct(source: bytes, i: int, expr: _TypeExpr) -> tuple[int, bool]:
    """Advance past one type-expression punctuation token; return ``(next_i, stop)``."""
    grouped = _step_type_group_open_close(source[i], i, expr)
    if grouped is not None:
        return grouped
    nxt = _step_type_operator(source, i, expr) or _step_type_inner_sep(source, i, expr)
    if nxt is not None:
        return nxt, False
    return i, _should_stop_type_expr(expr)


def _step_type_word(buf: _ScanBuf, i: int, expr: _TypeExpr) -> int | None:
    word, wend = _luau_word_at(buf.source, i, expr.end)
    if not word:
        return None
    resumed = (
        _luau_handle_typeof_in_type(buf, (i, wend), expr)
        if word == b"typeof"
        else None
    )
    expr.expect_atom = False
    return resumed if resumed is not None else wend


def _step_type_angle_or_noncode(buf: _ScanBuf, i: int, expr: _TypeExpr) -> int | None:
    skipped = _luau_skip_noncode(buf.source, i)
    if skipped >= 0:
        expr.expect_atom = False
        return min(skipped, expr.end)
    if buf.source[i] == ord("<") and buf.source[i : i + 2] != b"<<":
        return _luau_handle_angle_in_type(buf, i, expr)
    return None


def _step_type_word_or_byte(buf: _ScanBuf, i: int, expr: _TypeExpr) -> int:
    word_end = _step_type_word(buf, i, expr)
    return i + 1 if word_end is None else word_end


def _step_one_type_token(buf: _ScanBuf, i: int, expr: _TypeExpr) -> tuple[int, bool]:
    special = _step_type_angle_or_noncode(buf, i, expr)
    if special is not None:
        return special, False
    next_i, stop = _luau_step_type_punct(buf.source, i, expr)
    if stop or next_i > i:
        return next_i, stop
    return _step_type_word_or_byte(buf, i, expr), False


def _luau_scan_type_expr(buf: _ScanBuf, pos: int, expr: _TypeExpr) -> int:
    """Scan a Luau type expression, blanking generic fn heads and nested ``typeof(...)``."""
    i = pos
    while i < expr.end:
        i = _luau_skip_ws_and_comments(buf.source, i, expr.end)
        if i >= expr.end:
            break
        i, stop = _step_one_type_token(buf, i, expr)
        if stop:
            return i
    return i


def _read_type_decl_generics(
    source: bytes, p2: int, limit: int
) -> tuple[int, tuple[int, int] | None] | None:
    if _byte_at(source, p2, limit) != ord("<"):
        return p2, None
    gt_pos = _luau_close_angle(source, p2, limit)
    if gt_pos < 0:
        return None
    return _luau_skip_ws_and_comments(source, gt_pos + 1, limit), (p2, gt_pos)


def _is_single_equals(source: bytes, pos: int, limit: int) -> bool:
    return _byte_at(source, pos, limit) == ord("=") and source[pos : pos + 2] != b"=="


def _read_type_decl_name(source: bytes, word_end: int, limit: int) -> int | None:
    p = _luau_skip_ws_and_comments(source, word_end, limit)
    name, name_end = _luau_word_at(source, p, limit)
    if not name or name in _LUAU_KEYWORDS:
        return None
    return _luau_skip_ws_and_comments(source, name_end, limit)


def _maybe_blank_default_params(buf: _ScanBuf, bounds: tuple[int, int] | None) -> None:
    if bounds is not None:
        _luau_blank_default_type_params(buf, bounds)


def _luau_try_type_decl(buf: _ScanBuf, word_end: int, limit: int) -> int | None:
    """If at ``type Name[<...>] = ...``, sanitize header/RHS and return resume offset."""
    after_name = _read_type_decl_name(buf.source, word_end, limit)
    if after_name is None:
        return None
    gen = _read_type_decl_generics(buf.source, after_name, limit)
    if gen is None or not _is_single_equals(buf.source, gen[0], limit):
        return None
    _maybe_blank_default_params(buf, gen[1])
    return _luau_scan_type_expr(buf, gen[0] + 1, _TypeExpr(end=limit, is_top_rhs=True))


def _is_member_sep(source: bytes, p: int, limit: int) -> bool:
    return p < limit and source[p] in (ord("."), ord(":")) and source[p : p + 2] != b"::"


def _skip_qualified_fn_name(source: bytes, pos: int, limit: int) -> int:
    p = _luau_skip_ws_and_comments(source, pos, limit)
    while p < limit:
        w, wend = _luau_word_at(source, p, limit)
        if not w:
            break
        p = _luau_skip_ws_and_comments(source, wend, limit)
        if not _is_member_sep(source, p, limit):
            break
        p = _luau_skip_ws_and_comments(source, p + 1, limit)
    return p


def _luau_skip_fn_name_and_generics(source: bytes, pos: int, limit: int) -> int:
    """Advance past an optional ``M.Sub:foo`` name chain and ``<T...>`` type params."""
    p = _skip_qualified_fn_name(source, pos, limit)
    if p < limit and source[p] == ord("<"):
        gt = _luau_close_angle(source, p, limit)
        if gt >= 0:
            return _luau_skip_ws_and_comments(source, gt + 1, limit)
    return p


def _is_single_colon(source: bytes, pos: int, limit: int) -> bool:
    return _byte_at(source, pos, limit) == ord(":") and source[pos : pos + 2] != b"::"


def _scan_optional_return_type(buf: _ScanBuf, close: int, limit: int) -> int:
    after = _luau_skip_ws_and_comments(buf.source, close + 1, limit)
    if _is_single_colon(buf.source, after, limit):
        return _luau_scan_type_expr(buf, after + 1, _TypeExpr(end=limit, is_top_rhs=False))
    return close + 1


def _luau_scan_fn_signature(buf: _ScanBuf, fn_kw_end: int, limit: int) -> int:
    """Scan ``function ... (<params>) [: RetType]`` for parameter and return type annotations."""
    p = _luau_skip_fn_name_and_generics(buf.source, fn_kw_end, limit)
    if _byte_at(buf.source, p, limit) != ord("("):
        return max(p, fn_kw_end)
    close = _luau_close_paren(buf.source, p, limit)
    if close < 0:
        return p + 1
    _luau_scan_typed_bindings(buf, p + 1, close)
    return _scan_optional_return_type(buf, close, limit)


def _read_binding_head(source: bytes, i: int, limit: int) -> int | None:
    if source[i : i + 3] == b"...":
        return _luau_skip_ws_and_comments(source, i + 3, limit)
    w, wend = _luau_word_at(source, i, limit)
    if not w or w == b"function":
        return None
    return _luau_skip_ws_and_comments(source, wend, limit)


def _scan_one_binding_type(buf: _ScanBuf, i: int, limit: int) -> int:
    if not _is_single_colon(buf.source, i, limit):
        return i
    after = _luau_scan_type_expr(buf, i + 1, _TypeExpr(end=limit, is_top_rhs=False))
    return _luau_skip_ws_and_comments(buf.source, after, limit)


def _step_typed_binding(buf: _ScanBuf, i: int, limit: int) -> tuple[int, bool]:
    after_head = _read_binding_head(buf.source, i, limit)
    if after_head is None:
        return i, True
    nxt = _scan_one_binding_type(buf, after_head, limit)
    if _byte_at(buf.source, nxt, limit) != ord(","):
        return nxt, True
    return nxt + 1, False


def _luau_scan_typed_bindings(buf: _ScanBuf, start: int, limit: int) -> int:
    """Scan ``a: T1, b: T2`` (in ``local``, ``for``, or parameter lists)."""
    i = start
    while i < limit:
        i = _luau_skip_ws_and_comments(buf.source, i, limit)
        if i >= limit:
            break
        i, done = _step_typed_binding(buf, i, limit)
        if done:
            return i
    return i


def _luau_dispatch_local_or_for(buf: _ScanBuf, end: int, limit: int) -> int | None:
    p = _luau_skip_ws_and_comments(buf.source, end, limit)
    nw, _ = _luau_word_at(buf.source, p, limit)
    return _luau_scan_typed_bindings(buf, p, limit) if nw != b"function" else None


def _dispatch_unprefixed_word(
    buf: _ScanBuf, word: bytes, end: int, limit: int
) -> int | None:
    if word == b"function":
        return _luau_scan_fn_signature(buf, end, limit)
    if word in (b"local", b"for"):
        return _luau_dispatch_local_or_for(buf, end, limit)
    return None


def _luau_dispatch_word(
    buf: _ScanBuf, token: tuple[bytes, int, bytes], limit: int
) -> int | None:
    """If *token* ``(word, end, prev_tok)`` starts a type/signature/binding clause, scan it."""
    word, end, prev_tok = token
    if word == b"type" and prev_tok not in _LUAU_TYPE_STMT_PREV_BLOCKED:
        return _luau_try_type_decl(buf, end, limit)
    if prev_tok in (b".", b":"):
        return None
    return _dispatch_unprefixed_word(buf, word, end, limit)


def _step_code_token(
    buf: _ScanBuf, i: int, prev_tok: bytes, limit: int
) -> tuple[int, bytes]:
    if buf.source[i : i + 2] == b"::":
        nxt = _luau_scan_type_expr(buf, i + 2, _TypeExpr(end=limit, is_top_rhs=False))
        return nxt, b""
    word, end = _luau_word_at(buf.source, i, limit)
    if not word:
        tok, nxt = _luau_punct_at(buf.source, i, limit)
        return nxt, tok
    resumed = _luau_dispatch_word(buf, (word, end, prev_tok), limit)
    return (resumed, b"") if resumed is not None else (end, word)


def _luau_scan_code_range(buf: _ScanBuf, bounds: tuple[int, int]) -> None:
    """Scan Luau code in ``bounds`` for type declarations, casts, and annotations."""
    i, limit = bounds
    prev_tok = b""
    while i < limit:
        jumped = _advance_noncode_or_ws(buf.source, i, limit)
        if jumped >= 0:
            i = jumped
        else:
            i, prev_tok = _step_code_token(buf, i, prev_tok, limit)


def _apply_typeof_spans(out: bytearray, spans: list[tuple[int, int]]) -> None:
    for start, end in spans:
        out[start : start + 3] = b"any"
        out[start + 3 : end] = _NOT_LINE_BREAK_RE.sub(b" ", out[start + 3 : end])


def _apply_blank_spans(out: bytearray, spans: list[tuple[int, int]]) -> None:
    for start, end in spans:
        out[start:end] = _NOT_LINE_BREAK_RE.sub(b" ", out[start:end])


def _luau_apply_edits(buf: _ScanBuf) -> bytes:
    """Apply ``typeof(...)`` -> ``any   `` and blank spans preserving exact byte/newline offsets."""
    if not buf.blank_spans and not buf.typeof_spans:
        return buf.source
    out = bytearray(buf.source)
    _apply_typeof_spans(out, buf.typeof_spans)
    _apply_blank_spans(out, buf.blank_spans)
    return bytes(out)


def _has_luau_prep_triggers(source: bytes) -> bool:
    return b"@" in source or b"<" in source or b"type" in source


def _scan_unblanked_ranges(buf: _ScanBuf, initial_blanks: list[tuple[int, int]]) -> None:
    cursor = 0
    for b_start, b_end in initial_blanks:
        if cursor < b_start:
            _luau_scan_code_range(buf, (cursor, b_start))
        cursor = max(cursor, b_end)
    if cursor < len(buf.source):
        _luau_scan_code_range(buf, (cursor, len(buf.source)))


def prepare_luau_source(source: bytes) -> bytes:
    """Neutralize Luau syntax that ``tree-sitter-luau`` misparses, preserving offsets."""
    if not _has_luau_prep_triggers(source):
        return source
    initial_blanks = _luau_collect_type_fn_and_attr_spans(source)
    buf = _ScanBuf(source=source, blank_spans=list(initial_blanks))
    _scan_unblanked_ranges(buf, initial_blanks)
    return _luau_apply_edits(buf)
