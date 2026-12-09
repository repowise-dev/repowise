"""Byte-preserving source sanitizer for HarmonyOS ArkTS (``.ets``) files.

ArkTS is a TypeScript superset that adds declarative ArkUI syntax and
component declarations:

* ``struct Name { ... }`` declarations (including ``export struct`` and
  ``export default struct``), which ``tree-sitter-typescript`` rejects.
  Rewriting the 6-byte keyword ``struct`` to ``class `` keeps every byte
  offset and line number identical while letting decorators (``@Entry``,
  ``@Component``, ``@ComponentV2``, ``@CustomDialog``, ``@State``,
  ``@Prop``, ``@Link``, ``@Watch``, ``@Builder``) and heritage clauses
  parse natively.
* Decorators directly preceding standalone ``function`` declarations
  (``@Builder``, ``@Extend(Text)``, ``@AnimatableExtend(Text)``,
  ``@Styles``, ``@Concurrent``), which TypeScript only allows on classes
  and class members. Blanking those decorator spans in place preserves
  offsets and lets the function symbol parse cleanly.
* Declarative UI trailing builder blocks (``Column({ space: 8 }) { ... }``)
  and modifier chains attached to their closing brace
  (``}.width('100%').onClick(() => this.save())``), plus statement-initial
  modifier chains inside ``@Styles`` / ``@Extend`` bodies
  (``.width('100%')``). Rewriting a trailing UI block's ``{`` and ``}``
  to ``;`` and blanking the chained leading ``.`` keeps every inner call,
  callback, control-flow branch and byte offset intact.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import NamedTuple

_NEWLINE = 0x0A
_CARRIAGE_RETURN = 0x0D
_SPACE = 0x20
_SEMICOLON = 0x3B
_DOT = 0x2E
_SLASH = 0x2F
_STAR = 0x2A
_BACKSLASH = 0x5C
_DOLLAR = 0x24
_BACKTICK = 0x60
_LBRACE = 0x7B
_RBRACE = 0x7D
_LBRACKET = 0x5B
_RBRACKET = 0x5D

_IDENT_START = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz_$")
_IDENT_CONT = _IDENT_START | frozenset(b"0123456789")
_WS = frozenset(b" \t\r\n\f\v")

_CONTROL_PAREN_KEYWORDS = frozenset(
    {b"if", b"for", b"while", b"switch", b"catch", b"with", b"function", b"await"}
)
_REGEX_PREV_KEYWORDS = frozenset(
    {
        b"return",
        b"case",
        b"throw",
        b"in",
        b"of",
        b"typeof",
        b"void",
        b"delete",
        b"new",
        b"else",
        b"do",
        b"yield",
        b"await",
    }
)
# Punctuation / keywords after which ``{`` opens an object literal or type
# literal rather than a statement block. ``=>`` is deliberately excluded
# because an arrow body ``() => { ... }`` is a statement block.
_EXPR_OPEN_PREV = frozenset(
    {
        b"=",
        b"(",
        b"[",
        b",",
        b":",
        b"?",
        b"&&",
        b"||",
        b"??",
        b"!",
        b"~",
        b"+",
        b"-",
        b"*",
        b"/",
        b"%",
        b"&",
        b"|",
        b"^",
        b"==",
        b"!=",
        b"===",
        b"!==",
        b"<",
        b">",
        b"<=",
        b">=",
        b"return",
        b"throw",
        b"yield",
        b"await",
        b"typeof",
        b"void",
        b"delete",
        b"in",
        b"of",
    }
)
_STRUCT_PREV_OK = frozenset({b"", b";", b"{", b"}", b"export", b"default", b"declare", b")"})
_STRUCT_PREV_BLOCKED = frozenset(
    {b"const", b"let", b"var", b"function", b"type", b"interface", b"enum"}
)
_TOP_FN_PREFIXES = frozenset({b"export", b"default", b"async"})
_PUNCT_3 = frozenset({b"===", b"!==", b"...", b"??=", b"&&=", b"||="})
_PUNCT_2 = frozenset(
    {
        b"=>",
        b"==",
        b"!=",
        b"<=",
        b">=",
        b"&&",
        b"||",
        b"??",
        b"++",
        b"--",
        b"?.",
        b"+=",
        b"-=",
        b"*=",
        b"/=",
    }
)


class _Token(NamedTuple):
    kind: str  # "ident" | "punct" | "string" | "num" | "tmpl"
    start: int
    end: int
    text: bytes


def _scan_quoted(src: bytes, start: int, quote: int) -> int:
    """Return the byte offset just past a single- or double-quoted string."""
    n = len(src)
    i = start + 1
    while i < n:
        c = src[i]
        if c == _BACKSLASH:
            i += 2
            continue
        if c == quote:
            return i + 1
        i += 1
    return n


def _scan_template_chunk(src: bytes, start: int) -> tuple[int, bool]:
    """Scan from a backtick or closing ``}`` of ``${...}``."""
    n = len(src)
    i = start + 1
    while i < n:
        c = src[i]
        if c == _BACKSLASH:
            i += 2
            continue
        if c == _DOLLAR and i + 1 < n and src[i + 1] == _LBRACE:
            return i + 2, True
        if c == _BACKTICK:
            return i + 1, False
        i += 1
    return n, False


def _try_scan_regex(src: bytes, start: int) -> int | None:
    """If *start* opens a regex literal, return its end offset, else ``None``."""
    n = len(src)
    i = start + 1
    in_class = False
    while i < n:
        c = src[i]
        if c == _BACKSLASH:
            i += 2
            continue
        if c in (_NEWLINE, _CARRIAGE_RETURN):
            return None
        if c == _LBRACKET:
            in_class = True
        elif c == _RBRACKET:
            in_class = False
        elif c == _SLASH and not in_class:
            i += 1
            while i < n and src[i] in _IDENT_START:
                i += 1
            return i
        i += 1
    return None


def _can_start_regex(prev_kind: str, prev_text: bytes) -> bool:
    if prev_kind == "":
        return True
    if prev_kind == "punct":
        return prev_text not in (b")", b"]", b"++", b"--")
    return prev_kind == "ident" and prev_text in _REGEX_PREV_KEYWORDS


def _skip_ws_and_comments(src: bytes, i: int) -> int:
    """Advance *i* past whitespace and ``//`` or ``/* ... */`` comments."""
    n = len(src)
    while i < n:
        b = src[i]
        if b in _WS:
            i += 1
        elif b == _SLASH and i + 1 < n and src[i + 1] == _SLASH:
            j = src.find(b"\n", i + 2)
            i = n if j == -1 else j + 1
        elif b == _SLASH and i + 1 < n and src[i + 1] == _STAR:
            j = src.find(b"*/", i + 2)
            i = n if j == -1 else j + 2
        else:
            break
    return i


def _scan_ident_or_num(src: bytes, start: int) -> _Token | None:
    """Scan an identifier or numeric literal starting at *start*."""
    n = len(src)
    b = src[start]
    if b in _IDENT_START or b >= 0x80:
        i = start + 1
        while i < n and (src[i] in _IDENT_CONT or src[i] >= 0x80):
            i += 1
        return _Token("ident", start, i, src[start:i])
    if 0x30 <= b <= 0x39:
        i = start + 1
        while i < n and (src[i] in _IDENT_CONT or src[i] == _DOT):
            i += 1
        return _Token("num", start, i, b"")
    return None


def _scan_punct(src: bytes, i: int) -> _Token:
    """Scan a 1-, 2-, or 3-byte punctuation token starting at *i*."""
    n = len(src)
    if i + 3 <= n and src[i : i + 3] in _PUNCT_3:
        return _Token("punct", i, i + 3, src[i : i + 3])
    if i + 2 <= n and src[i : i + 2] in _PUNCT_2:
        return _Token("punct", i, i + 2, src[i : i + 2])
    return _Token("punct", i, i + 1, src[i : i + 1])


@dataclass
class _LexerState:
    tmpl_braces: list[int] = field(default_factory=list)
    brace_depth: int = 0
    prev_kind: str = ""
    prev_text: bytes = b""

    def record(self, tok: _Token) -> _Token:
        if tok.kind == "tmpl":
            self.prev_kind, self.prev_text = "punct", b"{"
        else:
            self.prev_kind, self.prev_text = tok.kind, tok.text
        return tok

    def consume_template(self, src: bytes, start: int, marker: bytes) -> _Token:
        end, entered = _scan_template_chunk(src, start)
        if entered:
            self.tmpl_braces.append(self.brace_depth)
            self.brace_depth += 1
            return self.record(_Token("tmpl", start, end, marker))
        return self.record(_Token("string", start, end, b""))


def _next_token(src: bytes, i: int, state: _LexerState) -> _Token:
    """Read one token from *src* at *i*, updating *state*."""
    b = src[i]
    if b in (0x27, 0x22):
        return state.record(_Token("string", i, _scan_quoted(src, i, b), b""))
    if b == _BACKTICK:
        return state.consume_template(src, i, b"`")
    if b == _SLASH and _can_start_regex(state.prev_kind, state.prev_text):
        regex_end = _try_scan_regex(src, i)
        if regex_end is not None:
            return state.record(_Token("string", i, regex_end, b""))
    word = _scan_ident_or_num(src, i)
    if word is not None:
        return state.record(word)
    if b == _RBRACE and state.tmpl_braces and state.brace_depth - 1 == state.tmpl_braces[-1]:
        state.brace_depth -= 1
        state.tmpl_braces.pop()
        return state.consume_template(src, i, b"}")
    tok = _scan_punct(src, i)
    if tok.text == b"{":
        state.brace_depth += 1
    elif tok.text == b"}":
        state.brace_depth = max(0, state.brace_depth - 1)
    return state.record(tok)


def _tokenize(src: bytes) -> list[_Token]:
    """Tokenize *src* while skipping comments and preserving exact byte spans."""
    n = len(src)
    i = 0
    tokens: list[_Token] = []
    state = _LexerState()
    while i < n:
        i = _skip_ws_and_comments(src, i)
        if i >= n:
            break
        tok = _next_token(src, i, state)
        tokens.append(tok)
        i = tok.end
    return tokens


def _blank_range(out: bytearray, start: int, end: int) -> None:
    """Overwrite *out[start:end]* with spaces while keeping line breaks."""
    for pos in range(start, end):
        if out[pos] not in (_NEWLINE, _CARRIAGE_RETURN):
            out[pos] = _SPACE


def _match_parens(tokens: list[_Token]) -> dict[int, int]:
    """Map each closing ``)`` token index to its matching ``(`` token index."""
    stack: list[int] = []
    matches: dict[int, int] = {}
    for idx, tok in enumerate(tokens):
        if tok.kind == "punct" and tok.text == b"(":
            stack.append(idx)
        elif tok.kind == "punct" and tok.text == b")" and stack:
            matches[idx] = stack.pop()
    return matches


def _consume_decorator(tokens: list[_Token], start_idx: int) -> tuple[int, int, int]:
    """Consume ``@Name(.Sub)?(...)`` starting at *start_idx*."""
    m = len(tokens)
    dec_start = tokens[start_idx].start
    j = start_idx + 1
    while j < m and tokens[j].kind == "ident":
        j += 1
        if j < m and tokens[j].text == b".":
            j += 1
        else:
            break
    if j < m and tokens[j].text == b"(":
        j = _skip_balanced_parens(tokens, j)
    return j, dec_start, tokens[j - 1].end


def _skip_balanced_parens(tokens: list[_Token], open_idx: int) -> int:
    """Return the token index just past the ``)`` matching ``(`` at *open_idx*."""
    m = len(tokens)
    depth = 1
    j = open_idx + 1
    while j < m and depth > 0:
        if tokens[j].text == b"(":
            depth += 1
        elif tokens[j].text == b")":
            depth -= 1
        j += 1
    return j


# Ceiling: a struct header (generics plus heritage) longer than this many
# tokens is left as ``struct`` and fails to parse. Real headers are a handful of
# tokens; the cap keeps a file full of bare ``struct x`` words linear instead of
# quadratic. Raise it if a real header ever needs more.
_STRUCT_HEADER_TOKEN_BUDGET = 256


def _has_struct_body_brace(tokens: list[_Token], start_idx: int) -> bool:
    """True when a ``{`` follows a struct's name/generics/heritage before any delimiter."""
    angle = 0
    for tok in tokens[start_idx : start_idx + _STRUCT_HEADER_TOKEN_BUDGET]:
        if tok.text == b"<":
            angle += 1
        elif tok.text == b">" and angle > 0:
            angle -= 1
        elif angle == 0 and tok.text == b"{":
            return True
        elif angle == 0 and tok.text in (b";", b"=", b"(", b")", b"}"):
            return False
    return False


def _is_struct_declaration(tokens: list[_Token], idx: int) -> bool:
    """True when ``struct`` at *idx* opens an ArkTS component declaration."""
    if idx + 1 >= len(tokens) or tokens[idx + 1].kind != "ident":
        return False
    prev = tokens[idx - 1] if idx > 0 else None
    if prev is not None:
        if prev.text == b".":
            return False
        if prev.text not in _STRUCT_PREV_OK and (
            prev.kind != "ident" or prev.text in _STRUCT_PREV_BLOCKED
        ):
            return False
    return _has_struct_body_brace(tokens, idx + 2)


def _callee_before_paren(tokens: list[_Token], open_paren: int) -> int | None:
    """Return the token index of the identifier preceding ``(``, stepping over ``<T>``."""
    idx = open_paren - 1
    if idx >= 0 and tokens[idx].text == b">":
        depth = 1
        idx -= 1
        while idx >= 0 and depth > 0:
            depth += 1 if tokens[idx].text == b">" else (-1 if tokens[idx].text == b"<" else 0)
            idx -= 1
    return idx if idx >= 0 and tokens[idx].kind == "ident" else None


def _is_ui_trailing_block(
    tokens: list[_Token],
    brace_idx: int,
    enclosing: str,
    paren_matches: dict[int, int],
) -> bool:
    """True when ``{`` at *brace_idx* opens an ArkUI trailing builder block."""
    if enclosing not in ("block", "ui_block") or brace_idx == 0:
        return False
    if tokens[brace_idx - 1].text != b")":
        return False
    open_paren = paren_matches.get(brace_idx - 1)
    if open_paren is None:
        return False
    callee_idx = _callee_before_paren(tokens, open_paren)
    if callee_idx is None or tokens[callee_idx].text in _CONTROL_PAREN_KEYWORDS:
        return False
    if callee_idx > 0 and tokens[callee_idx - 1].text == b"function":
        return False
    return not (
        callee_idx > 1
        and tokens[callee_idx - 1].text == b"*"
        and tokens[callee_idx - 2].text == b"function"
    )


def _classify_non_ui_brace(
    prev: _Token | None,
    enclosing: str,
    in_case_label: bool,
) -> str:
    """Classify a non-UI ``{`` as ``'object'`` or ``'block'``."""
    if prev is None or (prev.text == b":" and in_case_label):
        return "block"
    if prev.text in _EXPR_OPEN_PREV:
        return "object"
    if prev.text == b"{" and enclosing == "object":
        return "object"
    return "block"


@dataclass
class _RewriteState:
    tokens: list[_Token]
    out: bytearray
    paren_matches: dict[int, int]
    brace_stack: list[str] = field(default_factory=list)
    pending_header: str | None = None
    pending_top_decorators: list[tuple[int, int]] = field(default_factory=list)
    in_case_label: bool = False

    def flush_top_decorators(self, tok: _Token) -> None:
        if not self.pending_top_decorators or self.brace_stack:
            return
        if tok.kind == "ident" and tok.text == b"function":
            for ds, de in self.pending_top_decorators:
                _blank_range(self.out, ds, de)
            self.pending_top_decorators.clear()
        elif not (tok.kind == "ident" and tok.text in _TOP_FN_PREFIXES):
            self.pending_top_decorators.clear()

    def handle_ident(self, idx: int, tok: _Token) -> None:
        prev_text = self.tokens[idx - 1].text if idx > 0 else b""
        if tok.text == b"struct" and _is_struct_declaration(self.tokens, idx):
            self.out[tok.start : tok.end] = b"class "
            self.pending_header = "class"
        elif tok.text == b"class" and prev_text != b".":
            self.pending_header = "class"
        elif tok.text in (b"interface", b"enum") and prev_text != b".":
            self.pending_header = "type"
        elif tok.text in (b"case", b"default") and prev_text != b".":
            self.in_case_label = True

    def handle_open_brace(self, idx: int, tok: _Token) -> None:
        if self.pending_header is not None:
            self.brace_stack.append(self.pending_header)
            self.pending_header = None
        else:
            enclosing = self.brace_stack[-1] if self.brace_stack else "top"
            if _is_ui_trailing_block(self.tokens, idx, enclosing, self.paren_matches):
                self.out[tok.start] = _SEMICOLON
                self.brace_stack.append("ui_block")
            else:
                prev = self.tokens[idx - 1] if idx > 0 else None
                self.brace_stack.append(
                    _classify_non_ui_brace(prev, enclosing, self.in_case_label)
                )
        self.in_case_label = False

    def handle_close_brace(self, idx: int, tok: _Token) -> None:
        closed = self.brace_stack.pop() if self.brace_stack else "top"
        if closed == "ui_block":
            self.out[tok.start] = _SEMICOLON
            if idx + 1 < len(self.tokens) and self.tokens[idx + 1].text == b".":
                self.out[self.tokens[idx + 1].start] = _SPACE
        self.in_case_label = False

    def handle_punct(self, idx: int, tok: _Token) -> None:
        if tok.text == b"{":
            self.handle_open_brace(idx, tok)
        elif tok.text == b"}":
            self.handle_close_brace(idx, tok)
        elif tok.text == b";":
            self.pending_header = None
            self.in_case_label = False
        elif (
            tok.text == b"."
            and self.brace_stack
            and self.brace_stack[-1] in ("block", "ui_block")
            and idx > 0
            and self.tokens[idx - 1].text in (b"{", b";")
        ):
            self.out[tok.start] = _SPACE


def prepare_arkts_source(source: bytes) -> bytes:
    """Sanitize ArkTS-only syntax into byte-identical TypeScript for tree-sitter.

    Every byte offset and line break in *source* is preserved, so AST symbols,
    call sites, complexity metrics, dataflow slices and clone spans report the
    exact coordinates of the original ``.ets`` file.
    """
    if not source:
        return source
    tokens = _tokenize(source)
    if not tokens:
        return source

    state = _RewriteState(
        tokens=tokens,
        out=bytearray(source),
        paren_matches=_match_parens(tokens),
    )
    i = 0
    m = len(tokens)
    while i < m:
        tok = tokens[i]
        if not state.brace_stack and tok.text == b"@":
            next_i, dec_start, dec_end = _consume_decorator(tokens, i)
            state.pending_top_decorators.append((dec_start, dec_end))
            i = next_i
            continue
        state.flush_top_decorators(tok)
        if tok.kind == "ident":
            state.handle_ident(i, tok)
        elif tok.kind == "punct":
            state.handle_punct(i, tok)
        i += 1
    return bytes(state.out)
