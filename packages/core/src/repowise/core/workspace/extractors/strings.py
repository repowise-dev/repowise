"""String expressions as a recogniser reads them: arguments, literals, constants.

A URL, a queue name or a topic is written in source as an expression, not
always a literal: an interpolated string, a format call (``format!``,
``fmt.Sprintf``, ``String.format``), a concatenation, a name bound to one of
those earlier in the file, or a wrapper such as ``URI.create(...)``.
:func:`resolve_string` reads each of these into ``${expr}`` template text, per
language through a :class:`StringSyntax` table, and refuses when the expression
cannot be settled inside the file. A refused site is a missing edge; a guessed
one is a wrong edge.

**What folds and what is refused.** A name folds only when the file assigns it
exactly once, to a single string expression that itself resolves. Assigned
twice, or assigned anything else anywhere in the file, it is left unresolved.
File scope, not lexical scope: a single static assignment means the same thing
wherever it is read. An interpolated expression that is itself such a name is
inlined; any other expression becomes ``${expr}``. An escaped brace (``{{``) is
refused rather than corrupted, because no later step can tell it from a
parameter.

A JS condition ``host ? `${host}/api` : "/api"`` reads as ``${process.env.HOST}/api`` where
``host`` is a setting: ``process.env.HOST`` with no default or an empty one, or a name the file
sets once to it in a statement of one line. Refused: any other key, a negated, nested or
several-line condition, branches that differ after the hole, a tail that holds the key again, a
tail with no leading slash, a variable the bundler sets (``NODE_ENV``, ``import.meta.env.MODE``),
``process.env.K as string`` and ``process.env.K!``, a statement with no ``;`` that a comment
follows. A variable that the framework does not expose to the browser (no ``NEXT_PUBLIC_``) is
undefined in a client component; it is still named.

The bracket scanner here is quote- and template-aware and knows nothing about
comments; ``ingestion.framework_routes`` keeps its own comment-aware scanner.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from functools import cache, lru_cache
from itertools import pairwise
from operator import itemgetter

from .langs import CSHARP, GO, JAVA, JS_TS, KOTLIN, PHP, PYTHON, RUBY, RUST


@dataclass(frozen=True)
class StringSyntax:
    """How one language spells a string expression.

    ``template_quotes`` are quotes whose literal always interpolates (a JS
    backtick); ``template_prefixes`` are prefixes that switch interpolation on
    (Python ``f``, C# ``$``). ``interpolation`` matches one interpolated
    expression inside such a body; its first non-empty group is the expression.
    ``None`` means the body is already in ``${expr}`` form.

    ``format_heads`` name calls whose first argument is a template with
    ``placeholder`` holes; ``format_method`` is a method called on such a
    template (Python's ``"/x/{}".format(id)``). ``unwrap_heads`` name calls whose single argument
    *is* the value. ``join_heads`` name calls that join their arguments as URL
    segments (``Url.Combine(base, "items")``). ``concat`` is the string-concatenation operator, empty when
    the language's dialects do not fold concatenation. ``assignment`` locates
    ``name = rhs`` statements for constant folding; ``assignment_strip`` drops a
    trailing decoration from the right-hand side (Ruby's ``.freeze``).
    ``members`` locates a constant object or enum (``const Q = {``,
    ``enum Q {``), ending at its opening brace; each ``key: value`` or
    ``key = value`` entry folds as ``Q.key``. ``self_prefixes`` read a
    class's own member (PHP ``self::X``, Python ``self.X``), looked up as the
    bare name the class body assigns.
    """

    quotes: str = "\"'"
    prefixes: str = ""
    template_quotes: str = ""
    template_prefixes: str = ""
    interpolation: re.Pattern[str] | None = None
    refuse: re.Pattern[str] | None = None
    refuse_prefixes: str = ""
    format_heads: tuple[str, ...] = ()
    placeholder: re.Pattern[str] | None = None
    format_method: str = ""
    unwrap_heads: tuple[str, ...] = ()
    join_heads: tuple[str, ...] = ()
    concat: str = ""
    assignment: re.Pattern[str] | None = None
    assignment_strip: re.Pattern[str] | None = None
    members: re.Pattern[str] | None = None
    self_prefixes: tuple[str, ...] = ()


# ---------------------------------------------------------------------------
# Argument scanning
# ---------------------------------------------------------------------------

_QUOTES = "'\"`"

# How far a scan may run past its opening bracket. A stray quote in a comment
# desynchronises the scan, and without a bound every candidate after it would
# read to the end of the file.
SCAN_LIMIT = 50_000


# A run inside a string that cannot end it.
_STRING_RUN = re.compile(r"[^\\'\"`$]+")


@lru_cache(maxsize=16)
def _code_run(sep: str | None) -> re.Pattern[str]:
    """A run outside strings that opens and closes nothing and holds no *sep*."""
    return re.compile(rf"[^'\"`()\[\]{{}}{re.escape(sep or '')}]+")


def _scan(
    text: str,
    start: int,
    end: int,
    *,
    closer: str | None = None,
    sep: str | None = None,
    first_sep_only: bool = False,
) -> tuple[int, list[int]]:
    """Walk *text* from *start*, outside quotes and brackets.

    Returns ``(close, seps)``: the index of the *closer* that brings depth back
    to zero (-1 when none does before *end*), and every top-level *sep* index
    seen on the way. Nested ``${...}`` inside a template literal is tracked as
    ordinary depth, which is what makes ``` `/a/${f(x)}/b` ``` parse.
    """
    depth = 0
    # Open template literals, innermost last. A backtick inside a ``${...}``
    # opens a *nested* literal rather than closing the outer one, so the state
    # has to be a stack: ``fetch(`/a/${c ? `x` : `y`}/b`)`` otherwise reads the
    # inner backtick as the end of the string and desynchronises everything
    # after it.
    tmpl: list[int] = []
    quote: str | None = None
    seps: list[int] = []
    i = start
    code_run = _code_run(sep)
    while i < end:
        if run := (code_run if quote is None else _STRING_RUN).match(text, i, end):
            i = run.end()
            continue
        ch = text[i]
        if quote is not None:
            if ch == "\\":
                i += 2
                continue
            if quote == "`" and ch == "$" and i + 1 < end and text[i + 1] == "{":
                tmpl.append(depth)
                depth += 1
                quote = None
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in _QUOTES:
            quote = ch
        elif ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
            if tmpl and ch == "}" and depth == tmpl[-1]:
                tmpl.pop()
                quote = "`"  # back inside the template literal that opened it
            elif closer is not None and depth == 0 and ch == closer:
                return i, seps
        elif ch == sep and depth == 0:
            seps.append(i)
            if first_sep_only:
                break
        i += 1
    return -1, seps


def match_paren(content: str, open_idx: int, limit: int = SCAN_LIMIT, closer: str = ")") -> int:
    """Index of the bracket closing the one at *open_idx*, or -1.

    Quote- and template-aware so a parenthesis inside a string literal does not
    unbalance the scan. A call that does not close within *limit* characters
    is -1 as well. *closer* is ``}`` for a trailing lambda block.
    """
    return _scan(content, open_idx, min(len(content), open_idx + limit), closer=closer)[0]


def split_top_level(text: str, sep: str) -> list[str]:
    """Split *text* at each top-level *sep* character, outside quotes and brackets."""
    _, seps = _scan(text, 0, len(text), sep=sep)
    bounds = [-1, *seps, len(text)]
    return [text[a + 1 : b] for a, b in pairwise(bounds)]


def split_first_arg(args: str) -> tuple[str, str]:
    """Split an argument list into ``(first_arg, rest)`` at the top-level comma.

    Stops at that comma: the rest is returned unscanned, so a call whose second
    argument is a large options literal costs only its first argument.
    """
    _, seps = _scan(args, 0, len(args), sep=",", first_sep_only=True)
    if not seps:
        return args.strip(), ""
    return args[: seps[0]].strip(), args[seps[0] + 1 :]


def call_arguments(content: str, paren_offset: int, close: int | None = None) -> list[str] | None:
    """The top-level arguments of the call whose ``(`` is at *paren_offset*.

    ``None`` when the argument list does not close, so a recogniser can tell a
    scanner failure from a call with no arguments. *close* is the matching
    ``)`` when the caller has already found it. A ``{`` at *paren_offset*
    opens a composite literal (Go ``sarama.ProducerMessage{Topic: t}``), whose
    fields are read as its arguments.
    """
    if close is None:
        closer = "}" if content[paren_offset] == "{" else ")"
        close = match_paren(content, paren_offset, closer=closer)
    if close < 0:
        return None
    inner = content[paren_offset + 1 : close]
    if not inner.strip():
        return []
    return [a.strip() for a in split_top_level(inner, ",")]


# ---------------------------------------------------------------------------
# Expression resolution
# ---------------------------------------------------------------------------

NAME_RE = re.compile(r"[A-Za-z_$][\w$]*(?:(?:\.|::|->)[A-Za-z_]\w*)*")

# Already-template text: one ``${expr}`` interpolation, for folding a constant
# inside a body a language wrote in the target form to begin with.
_TEMPLATE_INTERP_RE = re.compile(r"\$\{([^{}]+)\}")

# Dropped from an interpolated expression (``settings.base.rstrip('/')``) so a
# base-token reader sees the attribute, not ``rstrip``.
_TRAILING_CALL_RE = re.compile(r"\.\s*\w+\s*\([^()]*\)\s*$")
# A dotted name converted to text: `id.toString()`, `name.strip()`, `encodeURIComponent(id)`.
_CONVERSION_RE = re.compile(
    NAME_RE.pattern + r"\.\s*(?:toString|trim|toLowerCase|toUpperCase|strip|lower|upper)\s*\(\s*\)"
    r"|encodeURIComponent\s*\(\s*" + NAME_RE.pattern + r"\s*\)"
)


@cache
def _literal_re(quotes: str, prefixes: str) -> re.Pattern[str]:
    alts = []
    if '"' in quotes:
        alts.append('"""')
    if "'" in quotes:
        alts.append("'''")
    alts.extend(re.escape(q) for q in quotes)
    prefix = f"[{re.escape(prefixes)}]*" if prefixes else ""
    return re.compile(
        rf"^(?P<prefix>{prefix})(?P<q>{'|'.join(alts)})(?P<body>.*)(?P=q)$", re.DOTALL
    )


@cache
def _head_re(heads: tuple[str, ...]) -> re.Pattern[str]:
    alts = "|".join(re.escape(h).replace(r"\ ", r"\s+") for h in heads)
    return re.compile(rf"^(?:{alts})\s*\(")


def _template_end(text: str, open_idx: int) -> int:
    """Index of the backtick closing the template literal opened at *open_idx*, or -1.

    A backtick inside a ``${...}`` hole opens a nested literal
    (`` `/a${q ? `?${q}` : ""}` ``), so each hole is skipped whole.
    """
    i, end = open_idx + 1, min(len(text), open_idx + SCAN_LIMIT)
    while i < end:
        ch = text[i]
        if ch == "`":
            return i
        if ch == "$" and text.startswith("{", i + 1):
            i = match_paren(text, i + 1, closer="}")
            if i < 0:
                return -1
        elif ch == "\\":
            i += 1
        i += 1
    return -1


def _parse_literal(text: str, syntax: StringSyntax) -> tuple[str, str, str] | None:
    """``(lowercased prefix, quote, body)`` when *text* is exactly one string literal."""
    text = text.strip()
    m = _literal_re(syntax.quotes, syntax.prefixes).match(text)
    if m is None:
        return None
    body, quote = m.group("body"), m.group("q")
    if quote in body and not (
        quote == "`"
        and quote in syntax.template_quotes
        and _template_end(text, m.start("q")) == len(text) - 1
    ):
        return None  # the literal ended and something else followed it
    return m.group("prefix").lower(), quote, body


def _interpolates(prefix: str, quote: str, syntax: StringSyntax) -> bool:
    # A triple quote interpolates when its single form does (Kotlin raw strings).
    return quote[0] in syntax.template_quotes or any(
        p in syntax.template_prefixes.lower() for p in prefix
    )


# The value recorded for a `self.X` the file assigns but does not settle: it
# resolves to nothing, so `self.X` is refused rather than read as a bare `X`.
_UNSETTLED = ""


def _lookup(name: str, constants: dict[str, str], syntax: StringSyntax) -> str | None:
    const = constants.get(name)
    if const is None and name.startswith("$"):
        const = constants.get(name[1:])  # a PHP variable, keyed without its sigil
    if const is None:
        for prefix in syntax.self_prefixes:
            if name.startswith(prefix):
                # A class's own member: its `self.X` binding first, else the bare `X`.
                bare = name[len(prefix) :]
                own = constants.get(syntax.self_prefixes[0] + bare)
                return own if own is not None else constants.get(bare)
    return const


def _fold(expr: str, syntax: StringSyntax, constants: dict[str, str]) -> str:
    """One interpolated expression as template text, inlining a plain constant.

    Only a constant whose own text does not interpolate is inlined: nothing in
    the corpus needs a second level, and a half-folded template would be wrong.
    """
    expr = expr.strip()
    const = _lookup(expr, constants, syntax)
    if const is not None:
        lit = _parse_literal(const, syntax)
        text = _literal_text(lit, syntax, {}) if lit is not None else None
        if text is not None and "${" not in text:
            return text
    return "${" + _TRAILING_CALL_RE.sub("", expr) + "}"


def _literal_text(
    parsed: tuple[str, str, str], syntax: StringSyntax, constants: dict[str, str]
) -> str | None:
    prefix, quote, body = parsed
    if any(p in syntax.refuse_prefixes for p in prefix):
        return None  # bytes, not text this layer records
    if not _interpolates(prefix, quote, syntax):
        return body
    if syntax.refuse is not None and syntax.refuse.search(body):
        return None
    if syntax.interpolation is None:
        if len(constants) == getattr(constants, "settings", 0):
            return body  # a setting is never inlined, so it alone folds no hole
        return _TEMPLATE_INTERP_RE.sub(lambda m: _fold(m.group(1), syntax, constants), body)

    def sub(m: re.Match[str]) -> str:
        expr = next(g for g in m.groups() if g is not None)
        return _fold(expr, syntax, constants)

    return syntax.interpolation.sub(sub, body)


def _format_template(text: str, syntax: StringSyntax, constants: dict[str, str]) -> str | None:
    """A ``format!("...")``-style call as template text, or ``None``."""
    if not syntax.format_heads:
        return None
    m = _head_re(syntax.format_heads).match(text)
    if m is None or syntax.placeholder is None:
        return None
    args = _whole_call_arguments(text, m.end() - 1)
    if not args:
        return None
    parsed = _parse_literal(args[0], syntax)
    if parsed is None:
        return None
    body = _literal_text(parsed, syntax, constants)
    return _template_holes(body, syntax) if body is not None else None


def _template_holes(body: str, syntax: StringSyntax) -> str:
    assert syntax.placeholder is not None
    # `%%` is a literal percent sign, not a hole.
    return syntax.placeholder.sub(lambda h: "%" if h.group() == "%%" else "${x}", body)


def _format_method(text: str, syntax: StringSyntax, constants: dict[str, str]) -> str | None:
    """A ``"/x/{}".format(id)``-style call as template text, or ``None``."""
    if not syntax.format_method or not text.endswith(")"):
        return None
    dot = text.rfind(syntax.format_method + "(")
    if dot <= 0 or syntax.placeholder is None:
        return None
    if match_paren(text, dot + len(syntax.format_method)) != len(text) - 1:
        return None  # the call does not run to the end of the expression
    parsed = _parse_literal(text[:dot], syntax)
    if parsed is None or (syntax.refuse is not None and syntax.refuse.search(parsed[2])):
        return None  # `{{` is a literal brace no later step can tell from a hole
    body = _literal_text(parsed, syntax, constants)
    return _template_holes(body, syntax) if body is not None else None


def _whole_call_arguments(text: str, paren: int) -> list[str] | None:
    """The arguments of the call at *paren* when the call is all of *text*.

    ``URI.create(BASE).resolve("/x")`` is not ``URI.create(BASE)``: reading the
    head alone would drop the path the request reaches.
    """
    close = match_paren(text, paren)
    if close < 0 or text[close + 1 :].strip():
        return None
    return call_arguments(text, paren, close)


def _unwrap(text: str, syntax: StringSyntax) -> str | None:
    """The single argument of a ``URI.create(...)``-style wrapper, or ``None``."""
    m = _head_re(syntax.unwrap_heads).match(text)
    if m is None:
        return None
    args = _whole_call_arguments(text, m.end() - 1)
    return args[0] if args and len(args) == 1 else None


# A run of slashes a segment join leaves (`"api/catalog/" + "/items"`), not a scheme's.
_SLASH_RUN_RE = re.compile(r"(?<!:)/{2,}")


def _join(text: str, syntax: StringSyntax, constants: dict[str, str]) -> str | None:
    """``Url.Combine(base, "items")`` as ``${base}/items``, or ``None``.

    Each argument is a segment that must resolve, except the first: a bare
    name there is the base and becomes a ``${name}`` hole. A later name the
    file does not settle (``new Uri(url, UriKind.Relative)``) refuses the call.
    """
    if not syntax.join_heads:
        return None  # `_head_re(())` would match any text opening with `(`
    m = _head_re(syntax.join_heads).match(text)
    if m is None:
        return None
    args = _whole_call_arguments(text, m.end() - 1)
    if not args or len(args) < 2:
        return None
    parts: list[str] = []
    for i, arg in enumerate(a.strip() for a in args):
        value = resolve_string(arg, syntax, constants)
        if value is None:
            if i or not NAME_RE.fullmatch(arg):
                return None
            value = _fold(arg, syntax, constants)
        parts.append(value)
    joined = parts[0]
    for part in parts[1:]:
        joined = joined.rstrip("/") + "/" + part.lstrip("/")
    return _SLASH_RUN_RE.sub("/", joined)


def _concat(text: str, syntax: StringSyntax, constants: dict[str, str]) -> str | None:
    """``a + "/x"`` as template text, or ``None`` when a piece is not readable."""
    if not syntax.concat or syntax.concat not in text:
        return None
    pieces = split_top_level(text, syntax.concat)
    if len(pieces) < 2:
        return None
    out: list[str] = []
    for i, piece in enumerate(pieces):
        piece = piece.strip()
        parsed = _parse_literal(piece, syntax)
        if parsed is not None:
            body = _literal_text(parsed, syntax, constants)
            if body is None:
                return None
            out.append(body)
        elif NAME_RE.fullmatch(piece) or (i and _CONVERSION_RE.fullmatch(piece)):
            # `id.toString()` past the first piece is the value of `id`; the
            # first piece is the base, and a call there stays refused.
            out.append(_fold(piece, syntax, constants))
        else:
            return None  # a call or an operator: not settled in this file
    return "".join(out)


# The start of a JS read of the environment, and the operators that give a value a fallback.
ENV_READ_RE = re.compile(r"(?:process\.env|import\.meta\.env)\b")
FALLBACK_OP_RE = re.compile(r"\|\||\?\?")


def fallback_operands(expr: str) -> list[str]:
    """The operands of *expr* split at each ``||`` and ``??``: ``a || ""`` gives ``["a", '""']``."""
    return [part.strip() for part in FALLBACK_OP_RE.split(expr)]


def setting_text(expr: str) -> str | None:
    """``${process.env.K}`` where the JS *expr* reads K with no default or an empty one."""
    read, *rest = fallback_operands(expr)
    if len(rest) > 1 or (rest and resolve_string(rest[0], JS_SYNTAX) != ""):
        return None
    return _env_hole(read)


@dataclass(frozen=True)
class Fallback:
    """A JS value read from *key*, else the empty text, with *tail* after it."""

    key: str
    tail: str


def fallback(text: str, syntax: StringSyntax, constants: dict[str, str]) -> Fallback | None:
    """The key and tail of the JS condition ``key ? `${key}/tail` : "/tail"``, else ``None``."""
    key, mark, rest = (part.strip() for part in text.partition("?"))
    branches = split_top_level(rest, ":")
    if not mark or not NAME_RE.fullmatch(key) or len(branches) != 2:
        return None
    then, other = (_parse_literal(branch, syntax) or ("", "", "") for branch in branches)
    if then[1] != "`":
        return None
    hole = _TEMPLATE_INTERP_RE.match(then[2])
    if hole is None or hole.group(1).strip() != key or not other[2].startswith("/"):
        return None
    if other[2] != then[2][hole.end() :] or (other[1] != "`" and "${" in other[2]):
        return None  # compared unfolded; a plain quote sends `${` as written
    if any(h.group(1).strip() == key for h in _TEMPLATE_INTERP_RE.finditer(other[2])):
        return None  # the key is the host in one branch and empty in the other
    tail = _literal_text(other, syntax, constants)
    return Fallback(key, tail) if tail is not None else None


def setting_of(key: str, constants: dict[str, str]) -> str | None:
    """``${process.env.K}`` where the JS *key* reads K, or is one of *constants* that does."""
    return setting_text(key) or setting_text(constants.get(key, ""))


def _condition(text: str, syntax: StringSyntax, constants: dict[str, str]) -> str | None:
    found = fallback(text, syntax, constants) if syntax is JS_SYNTAX else None
    read = found and setting_of(found.key, constants)
    return read + found.tail if found and read else None


def resolve_string(
    expr: str, syntax: StringSyntax, constants: dict[str, str] | None = None
) -> str | None:
    """The text *expr* denotes, or ``None`` when it cannot be resolved here.

    Interpolations come out as ``${expr}``, so a URL's base placeholder can be
    stripped and a path parameter collapsed with no per-language branch.
    """
    constants = constants or {}
    text = expr.strip()
    if text.startswith("(") and match_paren(text, 0) == len(text) - 1:
        return resolve_string(text[1:-1], syntax, constants)  # `(base + '/' + id)`
    parsed = _parse_literal(text, syntax)
    if parsed is not None:
        return _literal_text(parsed, syntax, constants)
    for fold in (_format_template, _format_method, _join, _concat, _condition):
        folded = fold(text, syntax, constants)
        if folded is not None:
            return folded
    if syntax.unwrap_heads:
        inner = _unwrap(text, syntax)
        if inner is not None:
            return resolve_string(inner, syntax, constants)
    if NAME_RE.fullmatch(text):
        # A bare name. Its value resolved without constants when it was
        # recorded, so this step cannot reach another bare name.
        const = _lookup(text, constants, syntax)
        if const is not None:
            return resolve_string(const, syntax, constants)
    return None


def inline_names(text: str, names: dict[str, str]) -> str:
    """Resolved template *text* with each ``${name}`` *names* holds replaced by its text.

    For values settled outside the file's own constants, whose text may keep a
    hole of its own (``${environment.apiUrl}/users``); :func:`_fold` inlines
    only hole-free constants.
    """
    return _TEMPLATE_INTERP_RE.sub(lambda m: names.get(m.group(1).strip(), m.group(0)), text)


_LEADING_NAME_RE = re.compile(r"\$\{\s*([$\w.]+)\s*\}")
# A base with a literal path after its host: `http://host/api`, `http://${host}/api`, `${HOST}/api`.
# *literal* is a host that is written out, its port open or not (`http://127.0.0.1:${port}`).
_BASE_WITH_PATH_RE = re.compile(
    r"(?P<host>(?P<literal>(?:https?:)?//[^/${}]*[\w\]](?::\$\{[^{}]+\})?)"
    r"|(?:https?:)?//[^/]+|\$\{[^{}]+\}(?:://[^/]+)?)(?P<path>/[^/${}?#][^${}?#]*)"
)


_WORD_RE = re.compile(r"[\w$]+")
_ASSIGNED_RE = re.compile(r"(?<![\w$.])([\w$]+)\s*[-+*/|&?:]{0,2}=(?![=>~])")
# The names each captures are bound by a function, a block or a loop. Spans are
# bounded, so text that opens none of them is read once.
_INNER_BINDING_RES = (
    # `def f(x)`, `function (x)`, `func (r *R) f(x string)`, `fun f(x: String)`
    re.compile(
        r"\b(?:def|function|func?|fn)\b[^(){}\n]{0,120}(?:\([^()]{0,200}\)[ \t]*\w*)?\(([^()]{0,2000})"
    ),
    # `(a, x) => `, `save(x): void {`, `void f(String x) throws E {`; a condition binds nothing
    re.compile(
        r"(?<!\bif)(?<!\bif )(?<!\bwhile)(?<!\bwhile )(?<!\bswitch)(?<!\bswitch )"
        r"\(([^()]{0,2000})\)\s{0,20}(?::[^(){};=?\n]{0,200}|throws\b[^(){};]{0,200})?(?:=>|\{)"
    ),
    re.compile(r"(?<![\w$])([\w$]+)\s{0,20}[=-]>"),
    re.compile(r"\{\s*([^{}()\n]{1,200}?)->"),  # Kotlin `{ a, x -> `
    re.compile(r"\bdef\s+[\w.?!]+[ \t]+([^(=\n]{1,200})"),  # Ruby `def f x`
    re.compile(r"(?<![\w$,])([\w$]+(?:[ \t]*,[ \t]*[\w$]+){1,8})[ \t]*:="),  # Go `x, err := `
    re.compile(r"[{o]\s*\|([^|\n]{1,200})\|"),  # Ruby `{ |x| `, `do |x|`
    re.compile(r"\bfor\b([^{;\n]{1,200}?)(?::|\bin\b)"),  # `for _, x := range`, `for x in`
    re.compile(r"\bas\s+([^()\n]{1,200})\)"),  # PHP `foreach ($xs as $x)`
)


@lru_cache(maxsize=16)
def _rebound_names(content: str) -> frozenset[str]:
    """Names *content* assigns more than once, or a function, block or loop in it also binds.

    One reading for every brace, Python and Ruby syntax, with no scope: such a
    name may mean another value where it is used, so it is not to be inlined.
    """
    assigned = Counter(m.group(1).lstrip("$") for m in _ASSIGNED_RE.finditer(content))
    names = {name for name, times in assigned.items() if times > 1}
    for pattern in _INNER_BINDING_RES:
        for m in pattern.finditer(content):
            names.update(word.lstrip("$") for word in _WORD_RE.findall(m.group(1)))
    return frozenset(names).union(*(b.names for b in _js_bindings(content)))


_JS_FUNCTION_RE = re.compile(r"\bfunction\b[^(){}\n]{0,120}\(([^()]{0,2000})")
_JS_DECLARED_RE = re.compile(r"\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)")


def js_bound_names(code: str) -> frozenset[str]:
    """Names the JS or TS *code*, its strings and comments blanked, declares or takes as parameters."""
    names = {m.group(1) for m in _JS_DECLARED_RE.finditer(code)}
    for pattern in (_JS_FUNCTION_RE, *_INNER_BINDING_RES[1:3]):
        for m in pattern.finditer(code):
            for parameter in split_top_level(m.group(1), ","):
                names.update(_parameter_names(parameter))
    return frozenset(names).union(*(b.names for b in _js_bindings(code)))


def _parameter_names(parameter: str) -> Iterator[str]:
    """The names one parameter binds: ``x`` of ``x: T = y``, ``a`` and ``c`` of ``{ a, b: c = d }``."""
    parameter = parameter.strip().removeprefix("...").strip()
    if parameter[:1] in ("{", "["):
        end = match_paren(parameter, 0, closer="}" if parameter[0] == "{" else "]")
        for entry in split_top_level(parameter[1:end], ","):
            yield from _parameter_names(entry.partition("=")[0].rpartition(":")[2])
    elif (name := re.match(r"[A-Za-z_$][\w$]*", parameter)) is not None:
        yield name.group()


def url_on_base(url: str, syntax: StringSyntax, constants: dict[str, str], content: str) -> str:
    """Resolved *url* with the path of the base it starts with, when *content* assigns that base one.

    A base placeholder is dropped from a URL's path, so one that holds a path of
    its own (``API = f"http://{HOST}/api"``) would name the wrong route. A
    literal host comes along; one that is not keeps the base's own name, which
    is what places the call (``${API}/api/users``). A base that is a host alone,
    whose path has a hole, or whose name is bound again (:func:`_rebound_names`) stays as it is.
    So does one with a hole glued on (``${API}${path}``): a wrapper, whose path is its caller's.
    """
    m = _LEADING_NAME_RE.match(url)
    base = base_with_path(m.group(1), syntax, constants, content) if m else None
    if base is None:
        return url
    rest = url[m.end() :]
    if rest.startswith("${"):
        return url
    path = base["path"].rstrip("/") if rest.startswith("/") else base["path"]
    return (base["literal"] or m.group()) + path + rest


def base_with_path(
    name: str, syntax: StringSyntax, constants: dict[str, str], content: str
) -> re.Match[str] | None:
    """The ``host``, its ``literal`` and the ``path`` of the base *content* assigns *name*."""
    raw = _lookup(name, constants, syntax)
    text = resolve_string(raw, syntax, constants) if raw else None
    base = _BASE_WITH_PATH_RE.fullmatch(text) if text else None
    return None if base is None or name.lstrip("$") in _rebound_names(content) else base


def string_constants(
    content: str, syntax: StringSyntax, code: str | None = None
) -> dict[str, str]:
    """Names *content* assigns exactly once, to a string expression that resolves.

    The value is the right-hand side's raw text, so an interpolating literal,
    a format call or a concatenation keeps its parts for :func:`resolve_string`
    to fold at the use site.

    *code*, when given, is *content* with comments and string bodies blanked at
    the same offsets. Assignments are located in it and their values read from
    *content*, so the example code in a docstring (``    url = "/docs/example"``)
    is not read as a real assignment.
    """
    if syntax.assignment is None:
        return {}
    text = content if code is None else code
    seen: dict[str, str | None] = {}
    # `self.X = ...` (group `own`): kept apart, so it never folds a bare `X`.
    owned: dict[str, str | None] = {}
    for m in syntax.assignment.finditer(text):
        if code is None and on_comment_line(content, m.start()):
            continue  # an example in a doc comment is not a binding
        name = m.group("name")
        rhs = content[m.start("rhs") : m.end("rhs")].strip()
        if syntax.assignment_strip is not None:
            rhs = syntax.assignment_strip.sub("", rhs).strip()
        into = owned if m.groupdict().get("own") else seen
        # A second assignment retires the name whatever it assigns: the reader
        # cannot tell which one reaches the use site.
        ends = _ends_statement(text, m.start("rhs"), m.end("rhs"))  # else `|| 'x'` may follow
        settled = resolve_string(rhs, syntax) is not None or _setting_entry(rhs, syntax, ends)
        into[name] = None if name in into or not settled else rhs
    for name, rhs in owned.items():
        # A `self.X` that does not settle, or that a class or module `X` also
        # assigns, blocks the `self.X` lookup alone: the bare `X` keeps folding.
        unsettled = rhs is None or name in seen
        seen[syntax.self_prefixes[0] + name] = _UNSETTLED if unsettled else rhs
    if syntax.members is not None:
        for m in syntax.members.finditer(text):
            if code is None and on_comment_line(content, m.start()):
                continue
            _fold_members(content, m.end() - 1, m.group("name"), syntax, seen)
    if syntax is JS_SYNTAX and "static" in content:
        _record_class_statics(content, seen)
    # `x += "/v1"` and `x, err = f()` rebind a name without the plain form.
    for m in _COMPOUND_ASSIGN_RE.finditer(text):
        seen[m.group(1)] = None
    for m in _MULTI_ASSIGN_RE.finditer(text):
        for name in m.group(1).replace(" ", "").split(","):
            seen[name.lstrip("$")] = None
    out = _Constants((name, text) for name, text in seen.items() if text is not None)
    out.settings = sum(_setting_entry(text, syntax) for text in out.values())
    return out


class _Constants(dict[str, str]):
    # How many entries are settings or conditions, counted once per file for `_literal_text`.
    settings = 0


def _setting_entry(rhs: str, syntax: StringSyntax, ends: bool = True) -> bool:
    # A setting, or a condition on a name, resolves only where its key is settled.
    return ends and syntax is JS_SYNTAX and bool(setting_text(rhs) or fallback(rhs, syntax, {}))


def _record_class_statics(content: str, seen: dict[str, str | None]) -> None:
    """Record each class's static fields as ``Name.field``, read from anywhere in the file.

    Runs after the object literals fold, so a ``const Api = {...}`` beside a class
    ``Api`` retires the key. A field the file also writes from outside
    (``Api.BASE = x``, ``Api[k] = x``, ``Object.assign(Api, ...)``, ``Reflect.set``)
    is no constant, nor is a class inside a comment.

    Ceiling: a write through an alias (``const C = Api; C.BASE = x``) or a dynamic
    one through ``this`` in a static member (``this[k] = x``) is not seen.
    """
    from repowise.core.ingestion.source_mask import mask_source

    code = mask_source(content, ".js")
    for cls in js_class_fields(content):
        if code[cls.start - 1] != "{":
            continue  # the class body opens inside a comment
        for field_name, rhs in cls.static_fields.items():
            key = cls.name + field_name.removeprefix("this")
            unsettled = (
                key in seen
                or resolve_string(rhs, JS_SYNTAX) is None
                or _static_rebinding_re(key).search(code) is not None
            )
            seen[key] = None if unsettled else rhs


def _static_rebinding_re(key: str) -> re.Pattern[str]:
    """A write to the static field *key* (``Api.BASE``) from outside its declaration."""
    cls, member = (re.escape(part) for part in key.split(".", 1))
    return re.compile(
        rf"(?<![\w$.]){cls}\s*(?:\.\s*{member}\s*[-+*/%?|&]*=(?![=>])|\[[^\]]*\]\s*[-+*/%?|&]*=(?![=>]))"
        rf"|(?:Object\s*\.\s*(?:assign|defineProperty|defineProperties)|Reflect\s*\.\s*set)\s*\(\s*{cls}\b"
    )


# The header stops at another `class` word, so `// the base class` above a
# declaration does not take the next word (`export`) as the class name.
_CLASS_OPEN_RE = re.compile(
    r"class(?<![\w$]class)\s+(?P<name>[A-Za-z_$][\w$]*)(?:\s+extends\s+(?P<base>[A-Za-z_$][\w$]*))?(?:(?!(?<![\w$.])class\b)[^{;])*\{"
)
# A class field and what it is set to: a declaration on its own line
# (`private base = x`, `base: string = x`) or `this.base = x` anywhere, with
# `op` set for a compound assignment (`this.base += x`).
_FIELD_DECL_RE = re.compile(
    r"(?:^[ \t]*|(?<=[{;])[ \t]*)"
    r"(?P<mods>(?:(?:private|protected|public|readonly|static|override)[ \t]+)*)"
    r"(?P<name>[A-Za-z_$][\w$]*)[ \t]*[?!]?(?:[ \t]*:[^=\n]+)?=(?![=>])[ \t]*"
    r"(?P<rhs>[^\n;]+?)(?:[ \t]*(?:;|\}[ \t]*$)|$)",
    re.MULTILINE,
)
_THIS_ASSIGN_RE = re.compile(
    r"this\s*\.\s*(?P<name>[A-Za-z_$][\w$]*)\s*(?P<op>[-+*/%?|&]*)=(?![=>])[ \t]*(?P<rhs>[^\n;]*)"
)
_BARE_NAME_RE = re.compile(r"[A-Za-z_$][\w$]*")


# A static member with a body at the top of a class body: a method
# (`static async get(id) {`, `static get url() {`) or a `static {` block.
_STATIC_MEMBER_RE = re.compile(
    r"^[ \t]*(?:(?:public|private|protected|override)[ \t]+)*static\b[^\n=;({]*(?P<open>[({])",
    re.MULTILINE,
)


@dataclass(frozen=True)
class ClassFields:
    """One class body's span and its fields: ``this.name -> rhs``, raw text.

    *static_fields* are what ``this.name`` reads inside the *static_spans*,
    the bodies of the class's static members, where ``this`` is the class,
    and what ``Name.name`` reads anywhere in the file, *name* being the class's.
    """

    start: int
    end: int
    fields: dict[str, str]
    static_fields: dict[str, str] = field(default_factory=dict)
    static_spans: tuple[tuple[int, int], ...] = ()
    name: str = ""
    base_name: str = ""

    def fields_at(self, pos: int) -> dict[str, str]:
        """The fields ``this.name`` reads at *pos*: static in a static member."""
        static = any(a <= pos < b for a, b in self.static_spans)
        return self.static_fields if static else self.fields


_BRACKET_RE = re.compile(r"[()\[\]{}]")
_OPENER = {")": "(", "]": "[", "}": "{"}


def _pairs_up(code: str) -> bool:
    """Whether every bracket of *code* closes the one opened last."""
    opened: list[str] = []
    for m in _BRACKET_RE.finditer(code):
        bracket = m.group()
        if bracket not in _OPENER:
            opened.append(bracket)
        elif not opened or opened.pop() != _OPENER[bracket]:
            return False
    return not opened


@lru_cache(maxsize=16)
def _bracket_text(content: str) -> str:
    """JS *content* to match brackets in: comments, strings and regexes blanked, offsets kept.

    A division read as a regex, or ``//`` in JSX text, makes the mask blank real
    code. Its brackets then rarely pair up, and *content* itself is returned.
    """
    from repowise.core.ingestion.source_mask import mask_source

    code = mask_source(content, ".js", strings=True)
    return code if _pairs_up(code) else content


def js_class_fields(content: str) -> list[ClassFields]:
    """The fields each class in *content* sets exactly once, per class body.

    A declaration counts only directly in the body (not a method's local
    ``url = x``). A ``static`` one is what ``this.base`` reads inside a static
    method, and no instance field. A field set twice, or by ``+=``, is not a
    constant, nor one set to a bare name (``this.base = base``), usually a
    constructor parameter shadowing any constant of that name. Innermost
    classes come first.

    Classes and their brackets are found in :func:`_bracket_text`, so neither an
    apostrophe in a comment nor a quote in a regex ends a body early.
    """
    if _CLASS_OPEN_RE.search(content) is None:
        return []
    code = _bracket_text(content)
    spans: list[tuple[int, int]] = []
    names: dict[tuple[int, int], str] = {}
    bases: dict[tuple[int, int], str] = {}
    for c in _CLASS_OPEN_RE.finditer(code):
        close = match_paren(code, c.end() - 1, len(content), closer="}")
        if close > 0:
            spans.append((c.end(), close))
            names[spans[-1]] = c.group("name")
            if c.group("base"):
                bases[spans[-1]] = c.group("base")
    out: list[ClassFields] = []
    for start, end in sorted(spans, key=lambda s: s[1] - s[0]):
        inner = [s for s in spans if start < s[0] and s[1] < end]
        statics = _static_spans(code, start, end)
        seen: dict[str, str | None] = {}
        seen_static: dict[str, str | None] = {}
        depth, at = 0, start
        for m in _FIELD_DECL_RE.finditer(content, start, end):
            depth += code.count("{", at, m.start()) - code.count("}", at, m.start())
            at = m.start()
            if depth == 0:
                _record(seen_static if "static" in m.group("mods") else seen, content, m)
        for m in _THIS_ASSIGN_RE.finditer(content, start, end):
            if not any(a <= m.start() < b for a, b in inner):
                in_static = any(a <= m.start() < b for a, b in statics)
                _record(seen_static if in_static else seen, content, m)
        fields = {name: rhs for name, rhs in seen.items() if rhs}
        static_fields = {name: rhs for name, rhs in seen_static.items() if rhs}
        if fields or static_fields or (start, end) in bases:
            out.append(
                ClassFields(
                    start,
                    end,
                    fields,
                    static_fields,
                    statics,
                    names[(start, end)],
                    bases.get((start, end), ""),
                )
            )
    return out


def _static_spans(code: str, start: int, end: int) -> tuple[tuple[int, int], ...]:
    """The bodies of the static members directly in the class body ``code[start:end]``."""
    out: list[tuple[int, int]] = []
    for m in _STATIC_MEMBER_RE.finditer(code, start, end):
        if code.count("{", start, m.start()) != code.count("}", start, m.start()):
            continue  # inside a member, not directly in the class body
        brace = m.start("open")
        if m.group("open") == "(":
            close = match_paren(code, brace)
            body = _JS_BODY_RE.match(code, close + 1) if close > 0 else None
            if body is None or body.group("arrow") or not body.group("open"):
                continue
            brace = body.start("open")
        close = match_paren(code, brace, closer="}")
        if close > 0:
            out.append((brace, close))
    return tuple(out)


def _record(seen: dict[str, str | None], content: str, m: re.Match[str]) -> None:
    if on_comment_line(content, m.start()):
        return
    name = "this." + m.group("name")
    rhs = m.group("rhs").strip()
    if JS_SYNTAX.assignment_strip is not None:
        rhs = JS_SYNTAX.assignment_strip.sub("", rhs).strip()
    refused = name in seen or m.groupdict().get("op") or _BARE_NAME_RE.fullmatch(rhs)
    seen[name] = None if refused else rhs


# One object or enum entry: comments before it, an identifier or quoted key,
# then `:` or `=`.
_MEMBER_RE = re.compile(
    r"""^(?:\s*(?://[^\n]*|/\*.*?\*/))*\s*"""
    r"""(?:(?P<id>[A-Za-z_$][\w$]*)|['"](?P<quoted>[\w$.-]+)['"])\s*[:=](?![=>])\s*(?P<value>.+?)\s*$""",
    re.DOTALL,
)
# A member value worth resolving: a string, a template, a name, or an object.
# A function body or a long expression is neither a constant nor cheap to read.
_MEMBER_VALUE_MAX = 512
_MEMBER_VALUE_START = frozenset("'\"`{$_") | frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
)


# A literal member value with a comment after it (`url: '/api' // was '/v1'`).
_LITERAL_THEN_COMMENT_RE = re.compile(
    r"""^(?P<lit>(?P<q>['"`])(?:(?!(?P=q))[^\\]|\\.)*(?P=q))\s*(?://[^\n]*|/\*.*?\*/)\s*$""",
    re.DOTALL,
)


# The start of a value that is one whole read of the environment, ``${process.env.NAME}``.
ENV_HOLE = "${process.env."
_ENV_READ_RE = re.compile(
    rf"""{ENV_READ_RE.pattern}(?:\.(?P<dot>[A-Za-z_]\w*)|\[\s*(?P<q>['"])(?P<index>[A-Za-z_]\w*)(?P=q)\s*\])"""
    r"""(?:\s*(?://[^\n]*|/\*(?:(?!\*/).)*\*/))*""",
    re.DOTALL,
)
# Variables that the bundler sets, not the deployment: Vite's own are on ``import.meta.env`` only.
_BUILT_IN_VARIABLES = {
    "process": frozenset({"NODE_ENV"}),
    "import": frozenset({"NODE_ENV", "BASE_URL", "MODE", "DEV", "PROD", "SSR"}),
}


def _env_hole(read: str) -> str | None:
    # ``${process.env.K}`` where *read* is one read of a variable the deployment sets.
    m = _ENV_READ_RE.fullmatch(read)
    key = m and (m.group("dot") or m.group("index"))
    built_in = _BUILT_IN_VARIABLES[read.partition(".")[0]] if key else ()
    return f"{ENV_HOLE}{key}}}" if key and key not in built_in else None


# An entry that holds only comments, such as the one after a trailing comma.
COMMENTS_RE = re.compile(r"(?:\s|//[^\n]*|/\*(?:(?!\*/).)*\*/)*", re.DOTALL)


def map_entry(entry: str) -> tuple[str, str, int] | None:
    """``(key, value source, value offset)`` of one ``key: value`` / ``key = value`` entry.

    Leading comments are skipped; a spread, a method or a bare enum member is
    ``None``.
    """
    m = _MEMBER_RE.match(entry)
    if m is None:
        return None
    return m.group("id") or m.group("quoted"), m.group("value"), m.start("value")


def _retire_env(seen: dict[str, str | None], name: str) -> None:
    # A later entry at name, or with no key, sets again a key read from the environment at or below it.
    for other, value in seen.items():
        if (other == name or other.startswith(f"{name}.")) and value and value.startswith(ENV_HOLE):
            seen[other] = None


def _fold_members(
    content: str,
    brace: int,
    prefix: str,
    syntax: StringSyntax,
    seen: dict[str, str | None],
    close: int | None = None,
    keep_env: bool = False,
) -> None:
    """Record each entry of the object literal opening at *brace* as ``prefix.key``.

    A nested object folds one level deeper (``Q.orders.created``); an entry
    that is not a string expression retires its name like any assignment.
    """
    if close is None:
        close = match_paren(content, brace, closer="}")
    if close < 0:
        return
    _, seps = _scan(content, brace + 1, close, sep=",")
    for start, end in pairwise([brace, *seps, close]):
        entry = content[start + 1 : end]
        member = map_entry(entry)
        if member is None:
            if not COMMENTS_RE.fullmatch(entry):
                # A spread, a shorthand, a method, a getter or a computed key may set any key here.
                seen[f"{prefix}.*"] = None
                if keep_env:
                    _retire_env(seen, prefix)
            continue
        key, value, value_at = member
        name = f"{prefix}.{key}"
        if keep_env:
            _retire_env(seen, name)
        if value[0] in _QUOTES and "/" in value and len(value) <= _MEMBER_VALUE_MAX:
            value = _LITERAL_THEN_COMMENT_RE.sub(r"\g<lit>", value)
        if keep_env and (env := _env_hole(value)) is not None:
            seen[name] = None if name in seen else env
            continue
        if value[0] not in _MEMBER_VALUE_START or len(value) > _MEMBER_VALUE_MAX:
            seen[name] = None
            continue
        if value[0] == "{":
            if value.endswith("}"):
                offset = start + 1 + value_at
                shut = offset + len(value) - 1
                _fold_members(content, offset, name, syntax, seen, shut, keep_env=keep_env)
            continue
        if syntax.assignment_strip is not None:
            value = syntax.assignment_strip.sub("", value).strip()
        seen[name] = None if name in seen or resolve_string(value, syntax) is None else value


# ``x += ...`` / ``$x .= ...``; the name is keyed without a PHP sigil.
_COMPOUND_ASSIGN_RE = re.compile(r"(?<![\w.$-])\$?([A-Za-z_]\w*)[ \t]*[+.]=(?!=)")
# ``a, b := f()`` / ``a, b = f()``: every name on the left is rebound.
_MULTI_ASSIGN_RE = re.compile(
    r"^[ \t]*(\$?[A-Za-z_]\w*(?:[ \t]*,[ \t]*\$?[A-Za-z_]\w*)+)[ \t]*:?=(?!=)", re.MULTILINE
)


def object_members(
    content: str, brace: int, syntax: StringSyntax, *, keep_env: bool = False
) -> dict[str, str | None]:
    """``key -> value source`` for each entry of the object literal opening at *brace*.

    The rules of a ``members`` constant: a nested object's keys are dotted, and
    an entry that is not a string expression is ``None``. An entry with no key
    of its own, such as a spread, is ``prefix.*``. With *keep_env*, an entry
    that is one read of the environment (``process.env.NAME``) is
    ``${process.env.NAME}``, unless an entry at it or at a parent, or an
    entry with no key, follows it.
    """
    seen: dict[str, str | None] = {}
    _fold_members(content, brace, "", syntax, seen, keep_env=keep_env)
    return {name[1:]: value for name, value in seen.items()}


# How far above a use a JS local's declaration is looked for.
_JS_LOCAL_WINDOW = 2_000


@cache
def _js_declaration_re(name: str) -> re.Pattern[str]:
    return re.compile(rf"(?:var|let|const)\s+{re.escape(name)}\s*(?::[^=;\n]{{1,200}})?=(?![=>])")


@cache
def _js_rebinding_re(name: str) -> re.Pattern[str]:
    """An assignment to *name* or a member of it, or a parameter of that name.

    A parameter is found with no scope: a function above the use that names it refuses, closed or not.
    A method with a return type that holds a brace or a ``?``, or that follows other text on its
    line, or whose brace is on a later line, is not read.
    """
    n = re.escape(name)
    head = (  # `save<T>(a, x)` up to the closing parenthesis and the space after it
        rf"(?!(?:if|for|while|switch|catch|with|await)\b)[A-Za-z_$][\w$]*\s*"
        rf"(?:<[^<>()]*(?:<[^<>()]*>[^<>()]*)*>\s*)?"
        rf"\([^()]*(?<![\w$.]){n}(?![\w$])[^()]*\)\s*"
    )
    return re.compile(
        rf"(?<![\w$.]){n}\s*(?:\.\s*[\w$]+\s*|\[[^\]]*\]\s*)?[-+*/|&?]?=(?![=>])"  # `x =`, `x.uri =`, `x['uri'] =`
        rf"|Object\.assign\s*\(\s*{n}(?![\w$])"
        rf"|function(?![\w$])[^(]*\([^)]*(?<![\w$.]){n}(?![\w$])[^)]*\)"  # `function (err, x)`
        rf"|(?<![\w$.]){n}\s*=>|\([^()]*(?<![\w$.]){n}(?![\w$])[^()]*\)\s*=>"  # `x =>`, `(a, x) =>`
        # A method shorthand `save(x) {`, with type parameters; a control header (`if (x) {`) is not one.
        rf"|(?<![\w$.]){head}\{{"
        # A return type (`save<T>(x: T): void {`) is read only where a class member starts, a line that
        # opens with modifiers: after `) :` a ternary (`c ? f(x) : {}`) or a case label (`case f(x): {`)
        # looks the same, and a `?` ends the return type (`f(x) : c ? {`). A return type that holds
        # a brace or a `?`, or that ends before the brace's line, is not read.
        rf"|(?m:^)[ \t]*(?:(?:public|private|protected|static|async|override|readonly|abstract)\s+)*"
        rf"{head}:[ \t]*[\w$][^{{}};=()?\n]*?\{{"
    )


def js_local_value(content: str, name: str, pos: int) -> str | None:
    """The value JS local *name* holds at *pos*, as source text, else ``None``.

    The right-hand side of the nearest ``var`` / ``let`` / ``const``
    declaration above *pos*, when the block declaring it is still open at
    *pos* and nothing assigns the name in between: ``var options = {...};
    request(options)``, where the file's constants refuse a name each handler
    declares again. A statement continued on the next line, an assignment to
    the name or one of its members, and a parameter of the same name between
    the two all refuse, as do a loop variable, a catch parameter and a destructured name of the same
    name that hold at the use (:func:`_js_bindings`). Ceiling: only the last
    :data:`_JS_LOCAL_WINDOW` characters are read.
    """
    decl: re.Match[str] | None = None
    for m in _js_declaration_re(name).finditer(content, max(0, pos - _JS_LOCAL_WINDOW), pos):
        if not on_comment_line(content, m.start()):
            decl = m
    if decl is None:
        return None
    _, ends = _scan(content, decl.end(), pos, sep="\n", first_sep_only=True)
    if not ends:
        return None  # the statement runs into the use
    statement = content[decl.end() : ends[0]].rstrip()
    if not statement.endswith(";") and not _ends_statement(content, decl.end(), ends[0]):
        return None  # the expression goes on past the line
    rhs = split_top_level(statement, ",")[0].strip().rstrip(";").strip()
    if len(split_top_level(rhs, ";")) > 1:
        return None  # another statement on the same line, which may change it
    if _block_end(content, ends[0], pos) < pos:
        return None  # the declaring block closed before the use
    if _js_rebinding_re(name).search(content, ends[0], pos):
        return None  # reassigned, mutated or shadowed before the use
    if _bound_after(content, name, decl.end(), pos):
        return None  # a loop variable, a catch parameter or a destructured name holds there
    return rhs or None


@dataclass(frozen=True)
class _Binding:
    """A place that gives names to the code around it: a loop header, a catch clause, a destructuring
    declaration. The names hold from *start* to *end*, offsets of the text; *head* is where the binding
    is written."""

    head: int
    start: int
    end: int
    names: frozenset[str]


_NON_SPACE_RE = re.compile(r"\S")
_OPEN_BEFORE_RE = re.compile(r"\(\s*$")
_DECLARATION_WORD_RE = re.compile(r"\s*(?:const|let|var)(?![\w$])\s*")
# A loop or catch header: `for (`, `for await (`, `catch (`; a call `p.catch(` is not one.
_HEADER_RE = re.compile(r"(?<![\w$.])(for(?:\s+await)?|catch)\s*\(")
_DESTRUCTURING_RE = re.compile(r"\b(?:const|let|var)\s*([\[{])")
_FOR_EACH_RE = re.compile(r"(?<![\w$])(?:of|in)(?![\w$])")


def _target_names(target: str) -> frozenset[str]:
    """The names a binding target holds: an identifier, or a pattern in ``{}`` or ``[]``. In a pattern
    only the target of each element binds: the value of ``key: target``, never the key, and never the
    default after ``=``."""
    target = target.strip().removeprefix("...").strip()
    if target[:1] not in ("{", "["):
        found = _BARE_NAME_RE.match(target)  # a type after `:` binds nothing
        return frozenset({found.group()}) if found else frozenset()
    names: frozenset[str] = frozenset()
    for element in split_top_level(target[1:-1], ","):
        value = split_top_level(split_top_level(element, "=")[0], ":")[-1]
        names |= _target_names(value)
    return names


def _declarator_names(declarator: str) -> frozenset[str]:
    """The names of one declarator, ``const`` or ``let`` word and initialiser left out."""
    left = split_top_level(declarator, "=")[0]
    return _target_names(_DECLARATION_WORD_RE.sub("", left, count=1))


def _skip_space(code: str, at: int) -> int:
    found = _NON_SPACE_RE.search(code, at)
    return found.start() if found else len(code)


def _scope_end(code: str, at: int) -> int:
    """Where the scope that begins at *at* ends: the end of the block that opens there, else the end
    of the expression or statement that does (:func:`_expression_end`). A block that never closes
    runs to the end of the text. Limit: a statement that goes on past a line break with no operator
    at the break, as a nested ``for (...)`` header on a line of its own, ends at the break.
    """
    if code[at : at + 1] == "{":
        close = match_paren(code, at, closer="}")
        return close + 1 if close >= 0 else len(code)
    end = _expression_end(code, at, min(len(code), at + SCAN_LIMIT))
    return end if end >= 0 else len(code)


def _block_end(code: str, at: int, end: int | None = None) -> int:
    """Where the block that holds *at* ends: its closing ``}`` before *end*, else the end of the
    text. *end* is :data:`SCAN_LIMIT` characters after *at* unless given."""
    text = "{" + code[at : at + SCAN_LIMIT if end is None else end]
    close = _scan(text, 0, len(text), closer="}")[0]
    return at + close - 1 if close >= 0 else len(code)


def _declared(inner: str) -> frozenset[str]:
    """The names a ``for (...)`` header declares: the left side of ``of`` or ``in``, or each declarator
    of a classic header (``let i = 0, j = 1``). The right side of each declares nothing."""
    parts = split_top_level(inner, ";")
    if len(parts) > 1:
        return frozenset().union(*map(_declarator_names, split_top_level(parts[0], ",")))
    m = _FOR_EACH_RE.search(inner)
    return _declarator_names(inner[: m.start()]) if m else frozenset()


def _header_bindings(code: str) -> Iterator[_Binding]:
    """The ``for`` headers and ``catch`` clauses of *code*, each holding its names in the body."""
    for m in _HEADER_RE.finditer(code):
        at = m.end() - 1
        close = match_paren(code, at)
        if close < 0:
            continue
        inner = code[at + 1 : close]
        names = _target_names(inner) if m.group(1) == "catch" else _declared(inner)
        body = _skip_space(code, close + 1)
        if names:
            yield _Binding(at, body, _scope_end(code, body), names)


def _destructuring_bindings(code: str) -> Iterator[_Binding]:
    for m in _DESTRUCTURING_RE.finditer(code):
        if _OPEN_BEFORE_RE.search(code, max(0, m.start() - 20), m.start()):
            continue  # in a loop header, which binds it for the loop only
        close = match_paren(code, m.end() - 1, closer="]" if m.group(1) == "[" else "}")
        if close >= 0:
            names = _target_names(code[m.end() - 1 : close + 1])
            yield _Binding(m.start(), close + 1, _block_end(code, close + 1), names)


@lru_cache(maxsize=16)
def _js_bindings(code: str) -> tuple[_Binding, ...]:
    """Every binding of the JS text *code*: a ``for`` or ``catch`` header, a destructuring declaration.
    Read once for the text. The parameters of a function are read by :func:`_js_rebinding_re`.

    Each binding is found from its head (a keyword and a parenthesis, or a declaration's bracket) and
    ends with the block, the statement or the group that holds it, so a loop that closed does not
    bind the name after it. Ceiling: *code* is read as written, so a header inside a string literal
    can add a binding, which only refuses a local.
    """
    return (*_header_bindings(code), *_destructuring_bindings(code))


_JS_PARAMETER_RES = _INNER_BINDING_RES[1:3]  # `(a, x) => `, `save(x): void {`; `x => `
_JS_VARIABLE_RE = re.compile(r"\b(?:let|var)\s+([A-Za-z_$][\w$]*)")


class _JsScopes:
    """Where a parameter, a ``let``, a ``var`` or a binding of :func:`_js_bindings` holds its
    name in one JS or TS text.

    Ceiling: a parameter list that holds a parenthesis (``(done: () => void, base) =>``) or a
    return type that holds a brace is not read, nor is a ``const`` declared again.
    """

    def __init__(self, content: str) -> None:
        self._code = code = _bracket_text(content)
        #: ``name -> (start, end)``, or what finds the end once the name is asked for.
        self.names: dict[str, list[tuple[int, int | Callable[[str, int], int]]]] = {}
        self._hidden: dict[str, list[tuple[int, int]]] = {}
        for pattern in _JS_PARAMETER_RES:
            for m in pattern.finditer(code):
                body = m.end() - 1 if code[m.end() - 1] == "{" else _skip_space(code, m.end())
                for parameter in split_top_level(m.group(1), ","):
                    for name in _parameter_names(parameter):
                        self.names.setdefault(name, []).append((body, _scope_end))
        for m in _JS_VARIABLE_RE.finditer(code):
            self.names.setdefault(m.group(1), []).append((m.end(), _block_end))
        for binding in _js_bindings(code):
            for name in binding.names:
                self.names.setdefault(name, []).append((binding.start, binding.end))

    def hides(self, name: str, pos: int) -> bool:
        """Whether *name* at *pos* is one of these, and not the file's constant."""
        if name not in self._hidden:
            self._hidden[name] = self._spans(name)
        spans = self._hidden[name]
        at = bisect_right(spans, pos, key=itemgetter(0)) - 1
        return at >= 0 and pos < spans[at][1]

    def _spans(self, name: str) -> list[tuple[int, int]]:
        """The scopes that hold *name*, in order and apart from each other."""
        own = re.search(rf"\bconst\s+{re.escape(name)}(?![\w$])", self._code)
        out: list[tuple[int, int]] = []
        for start, end in sorted(self.names.get(name, ()), key=itemgetter(0)):
            end = end if isinstance(end, int) else end(self._code, start)
            if own is not None and start <= own.start() < end:
                continue  # the constant is declared inside, so it is the nearer one
            if out and start <= out[-1][1]:
                out[-1] = (out[-1][0], max(out[-1][1], end))
            else:
                out.append((start, end))
        return out


@lru_cache(maxsize=16)
def _js_scopes(content: str) -> _JsScopes:
    return _JsScopes(content)


def constants_at(
    constants: dict[str, str], content: str, pos: int, syntax: StringSyntax
) -> dict[str, str]:
    """*constants* of *content* without those another binding of their name hides at *pos*.

    ``const base = '/all'`` says nothing of ``base`` in ``function f(base) { get(base + '/x') }``.
    JS and TS only.
    """
    if syntax is not JS_SYNTAX or not constants:
        return constants
    scopes = _js_scopes(content)
    roots = {name.partition(".")[0] for name in constants} & scopes.names.keys()
    hidden = {name for name in roots if scopes.hides(name, pos)}
    if not hidden:
        return constants
    out = _Constants((k, v) for k, v in constants.items() if k.partition(".")[0] not in hidden)
    out.settings = sum(_setting_entry(text, syntax) for text in out.values())
    return out


def _bound_after(content: str, name: str, after: int, pos: int) -> bool:
    """Whether a binding of *name* written after *after* holds at *pos* of *content*; one written on a
    line that is a comment is not one."""
    return any(
        name in b.names and after < b.start <= pos < b.end and not on_comment_line(content, b.head)
        for b in _js_bindings(content)
    )


# A typed local declaration (`var uri = `, `string url = `, `Uri? u = `). The
# word before the name is its type, unless it is a keyword (`else uri = x`).
_LOCAL_DECL = r"\b(?P<type>\w+)[>\[\]?]*[ \t]+{name}[ \t]*=(?![=>])"
_NOT_A_TYPE = frozenset({"else", "return", "await", "yield", "throw", "case", "do"})
# A modifier marks a field, whose other assignments may sit in any method.
_MEMBER_MODIFIER_RE = re.compile(r"\b(?:private|public|protected|internal|static|readonly|const)\b")
_BRACE_RE = re.compile(r"[{}]")
# How far above a use :func:`enclosing_local` looks for the declaration.
LOCAL_WINDOW = 8_000


def enclosing_local(content: str, code: str, name: str, offset: int) -> str | None:
    """The right-hand side of the local *name* a use at *offset* reads, else ``None``.

    For a brace language whose locals are block scoped (C#): the nearest
    declaration of *name* above *offset* counts only when its block still
    encloses the use and nothing reassigns *name* in between, so the same
    ``var uri`` in each of a file's methods reads as each method's own. A
    declaration with a modifier is a field and is not read here.
    *code* is *content* with comments and string bodies blanked at the same
    offsets. Only the :data:`LOCAL_WINDOW` characters above the use are read,
    so a file of many calls stays linear; a declaration further up is refused.
    """
    n = re.escape(name)
    decls = list(re.compile(_LOCAL_DECL.format(name=n)).finditer(code, max(0, offset - LOCAL_WINDOW), offset))
    if not decls or decls[-1].group("type") in _NOT_A_TYPE:
        return None
    decl = decls[-1]
    if _MEMBER_MODIFIER_RE.search(code, code.rfind("\n", 0, decl.start()) + 1, decl.start()):
        return None
    rhs = decl.end()
    semi = code.find(";", rhs, offset)
    if semi < 0:
        return None
    depth = 0
    for brace in _BRACE_RE.finditer(code, semi, offset):
        depth += 1 if brace.group() == "{" else -1
        if depth < 0:
            return None  # the declaring block closed before the use
    # Reassigned (`x = `, `x += `, `out x`, `ref x`, `(x, y) = `) or shadowed
    # by a lambda parameter (`x => `) between the declaration and the use.
    rebound = re.compile(
        rf"(?<![\w.]){n}\s*(?:[-+?]*=(?!=)|,[^;=]*\)\s*=(?![=>]))|\b(?:out|ref)\s+(?:var\s+)?{n}\b"
    )
    if rebound.search(code, semi, offset):
        return None
    return content[rhs:semi].strip()


# A `(` that opens a condition or a catch binding, not a parameter list.
_CONTROL_PAREN_RE = re.compile(r"\b(?:if|for|while|switch|catch|with)\s*$")
# What follows a parameter list: an optional return type with no brace in it,
# then a block body, an arrow into a block, or an arrow into an expression.
# The match ends at the `{` or the `=>`, so the return type reads up to them.
_JS_BODY_RE = re.compile(
    r"\s*(?::[^{};=`]*?)?\s*(?:(?P<arrow>=>)\s*)?(?P<open>\{)?(?:(?<=\{)|(?<==>))"
)


def js_first_parameter_scope(content: str, name: str, offset: int) -> bool:
    """Whether *name* is the first parameter of a JS function whose body holds *offset*.

    Reads the function declarations, methods and arrows above *offset* within
    :data:`LOCAL_WINDOW`, with block and expression bodies, and any enclosing
    one counts, so ``function api(path) { return retry(() => fetch(`/v1${path}`)) }``
    holds the call through ``api``. Ceiling: a return type with a brace in it
    (``: Promise<{ ok: boolean }>``) is not read as a definition.
    """
    n = re.escape(name)
    first = re.compile(rf"\(\s*(?:\.\.\.)?{n}(?![\w$])|(?<![\w$.]){n}(?=\s*=>)")
    for m in first.finditer(content, max(0, offset - LOCAL_WINDOW), offset):
        if m.group().startswith("("):
            if _CONTROL_PAREN_RE.search(content, max(0, m.start() - 8), m.start()):
                continue
            close = match_paren(content, m.start())
            if close < 0 or close >= offset:
                continue
            body = _JS_BODY_RE.match(content, close + 1)
        else:
            body = _JS_BODY_RE.match(content, m.end())
        if body is None or not (body.group("arrow") or body.group("open")):
            continue
        if body.group("open"):
            end = match_paren(content, body.start("open"), closer="}")
            if body.start("open") < offset and (end < 0 or offset < end):
                return True
        elif _expression_holds(content, body.end(), offset):
            return True
    return False


def _expression_holds(content: str, start: int, offset: int) -> bool:
    """Whether an arrow's expression body starting at *start* runs on to *offset*."""
    return _expression_end(content, start, offset) < 0


def _expression_end(code: str, at: int, end: int) -> int:
    """Where the JS expression or statement that starts at *at* ends before *end*, else -1: at the
    bracket that closes the group around it, at a top-level ``;`` or ``,``, or at a top-level line
    break that ends the statement (:func:`_ends_statement`, automatic semicolon insertion)."""
    text = "(" + code[at:end]
    ends = [at + c - 1 for c in (_scan(text, 0, len(text), closer=c)[0] for c in ")]}") if c >= 0]
    for sep in ";,":
        ends += _scan(code, at, end, sep=sep, first_sep_only=True)[1]
    line = at
    while breaks := _scan(code, line, end, sep="\n", first_sep_only=True)[1]:
        if _ends_statement(code, at, breaks[0]):
            ends.append(breaks[0])
            break
        line = breaks[0] + 1
    return min(ends, default=-1)


# A line that carries on the expression above it: a member, an operator or a ternary.
_CONTINUED_LINE_RE = re.compile(r"\s*(?:[.?:+\-*/%&|]|=>)")


def _ends_statement(content: str, start: int, newline: int) -> bool:
    """Whether the line break at *newline* ends the expression or statement begun at *start*:
    it has text before the break and no operator carries it on, at the end of that text or at the
    start of the next line."""
    before = content[start:newline].rstrip()
    if not before or before[-1] in "+-*/%&|?:=.":
        return False  # the body starts on the next line, or an operator carries on
    return _CONTINUED_LINE_RE.match(content, newline + 1) is None


def on_comment_line(content: str, offset: int) -> bool:
    """True when the line holding *offset* starts as a line or block comment."""
    start = max(content.rfind("\n", 0, offset) + 1, offset - 200)
    return content[start:offset].lstrip().startswith(("//", "#", "*", "/*"))


def unescape_backslashes(text: str) -> str:
    """A literal body's ``\\\\`` as the one backslash it stands for.

    Bodies are read raw, which keeps a path or queue name byte-exact; a value
    that is itself a pattern or a namespaced name (a Java regex, a PHP class
    in a JS string) is compared after this.
    """
    return text.replace("\\\\", "\\")


def literal_span(content: str, m: re.Match[str], group: int) -> str:
    """The source text of a quoted literal whose *body* is *group* of *m*.

    For a recogniser whose regex captures the text between the quotes: the
    slice one character wider on each side is the literal as written, which is
    what :func:`resolve_string` reads. A template literal whose capture stopped
    at a quote inside a ``${...}`` hole is read to its real closing backtick.
    Any other capture that stopped at a different quote is closed with its own
    opening quote, so the text read is the prefix the regex saw and the row is kept.
    """
    start, end = m.start(group), m.end(group)
    quote = content[start - 1]
    if quote == "`" and "${" in content[start:end]:
        end = max(end, _template_end(content, start - 1))
    return quote + content[start:end] + quote


# ---------------------------------------------------------------------------
# Selecting an argument
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Arg:
    """Where a call carries a value: a keyword or map key first, else a position.

    ``keys`` match a keyword argument (``queue='jobs'``, ``topics = "a"``) or a
    key of a map-literal argument (``{ topic: 'a' }``, ``['queue' => 'a']``).
    A value that is an array literal yields each element. ``variadic`` reads
    every positional argument from ``pos`` on (``ConsumeTopics("a", "b")``),
    keyword arguments left out.
    """

    keys: tuple[str, ...] = ()
    pos: int | None = None
    variadic: bool = False


# One map entry's key: a quoted string or an identifier, then `:` or `=>`.
_MAP_KEY_RE = re.compile(r"""^(?:'[^']*'|"[^"]*"|[A-Za-z_$][\w$]*)\s*(?:=>|:(?!:))""")


@cache
def _keyword_re(keys: tuple[str, ...]) -> re.Pattern[str]:
    alts = "|".join(re.escape(k) for k in keys)
    return re.compile(
        rf"""^['"]?(?:{alts})['"]?\s*(?:=>|:(?!:)|=(?!=))\s*(?P<value>.+)$""", re.DOTALL
    )


def _bracketed(text: str) -> bool:
    return len(text) >= 2 and text[0] in "[{" and text[-1] in "]}"


def _map_entries(text: str) -> list[str] | None:
    """The entries of a map literal (``{a: 1}``, ``['a' => 1]``), or ``None`` if *text* is not one."""
    if not _bracketed(text):
        return None
    entries = [e.strip() for e in split_top_level(text[1:-1], ",") if e.strip()]
    # `any`: a JS object may mix `key: value` with shorthand `{ topic, messages }`.
    if any(_MAP_KEY_RE.match(e) for e in entries):
        return entries
    return None


# A typed collection literal's head, before its `{`: `new[]`, `new string[]`,
# `new List<string>` (C#, Java arrays), `[]string` (Go).
_TYPED_COLLECTION_RE = re.compile(
    r"(?:new\s*(?:[A-Za-z_][\w.]*\s*(?:<[^<>]*>)?)?\s*(?:\[\s*\])?|\[\]\s*[A-Za-z_][\w.]*)\s*(?=\{)"
)
# A keyword argument, which a variadic read leaves out (`bootstrap_servers=x`).
_KEYWORD_ARG_RE = re.compile(r"^[A-Za-z_]\w*\s*=(?!=)")


def _elements(value: str) -> list[str]:
    """*value*'s elements if it is an array or typed collection literal, else ``[value]``."""
    head = _TYPED_COLLECTION_RE.match(value)
    if head is not None and value.endswith("}"):
        value = value[head.end() :]
    if _bracketed(value) and _map_entries(value) is None:
        return [e.strip() for e in split_top_level(value[1:-1], ",") if e.strip()]
    return [value]


def _keyword_value(args: list[str], keys: tuple[str, ...]) -> str | None:
    """The value of the first keyword argument or map entry named one of *keys*."""
    pattern = _keyword_re(keys)
    for a in args:
        for entry in _map_entries(a) or [a]:
            m = pattern.match(entry)
            if m is not None:
                return m.group("value").strip()
    return None


def select_argument(args: list[str], arg: Arg) -> list[str]:
    """The source text of the value(s) *arg* selects from *args*, arrays expanded."""
    value = _keyword_value(args, arg.keys) if arg.keys else None
    if value is None and arg.variadic and arg.pos is not None:
        rest = [a for a in args[arg.pos :] if not _KEYWORD_ARG_RE.match(a)]
        return [e for a in rest for e in _elements(a)]
    if value is None and arg.pos is not None and arg.pos < len(args):
        value = args[arg.pos]
    if value is None:
        return []
    return _elements(value)


def resolve_argument(
    args: list[str],
    arg: Arg,
    syntax: StringSyntax,
    constants: dict[str, str],
    normalize: Callable[[str], str | None] | None = None,
) -> tuple[list[str], bool]:
    """``(values, refused)`` for *arg*: each selected value resolved to plain text.

    A value that does not resolve, or resolves to a template with a hole in
    it or a Spring expression (``#{...}``, evaluated at startup), is dropped
    and ``refused`` is set, so a caller can tell "the call did not say" from
    "the call said something this file cannot settle".
    *normalize* maps the resolved text first (a queue URL to its last
    segment, a parameter to ``{param}``), so a hole it removes is no hole.
    """
    values: list[str] = []
    refused = False
    for raw in select_argument(args, arg):
        text = resolve_string(raw, syntax, constants)
        if text is not None and "#{" in text:
            text = None  # before *normalize*, which turns `chat#${id}` into `chat#{param}`
        if text is not None and normalize is not None:
            text = normalize(text)
        if text is None or "${" in text:
            refused = True
        else:
            values.append(text.strip())
    return values, refused


# ---------------------------------------------------------------------------
# Per-language syntax tables
# ---------------------------------------------------------------------------

_C_FORMAT_PLACEHOLDER_RE = re.compile(r"%%|%[-+ #0]*\d*(?:\.\d+)?[a-zA-Z]")
# Node's `util.format` specifiers only, so `%20` in a URL stays text.
_NODE_FORMAT_PLACEHOLDER_RE = re.compile(r"%%|%[sdifjoOc]")
_BRACE_PLACEHOLDER_RE = re.compile(r"\{[^}]*\}")
_BRACE_INTERP_RE = re.compile(r"(?<!\{)\{([^{}]+)\}(?!\})")
_ESCAPED_BRACE_RE = re.compile(r"\{\{|\}\}")

# ``const NAME = <expr>`` only: a ``let`` or ``var`` may be reassigned by a
# plain ``NAME = ...`` this reader does not track. ``as const`` and the
# statement's ``;`` (with any comment after it) are not part of the value.
JS_SYNTAX = StringSyntax(
    quotes="\"'`",
    template_quotes="`",
    format_heads=("util.format",),
    placeholder=_NODE_FORMAT_PLACEHOLDER_RE,
    concat="+",
    assignment=re.compile(
        # The boundary is checked behind the literal, so the regex keeps its
        # literal prefix and is not tried at every offset of the file.
        r"const(?<![\w$]const)[ \t]+(?P<name>[A-Za-z_$][\w$]*)(?:[ \t]*:[^=\n]+)?[ \t]*=(?![=>])"
        r"[ \t]*(?P<rhs>[^\n]+)$",
        re.MULTILINE,
    ),
    assignment_strip=re.compile(r"\s*(?:as\s+const\s*)?;[^'\"`]*$|\s+as\s+const\s*$"),
    members=re.compile(
        r"(?:const(?<![\w$]const)|enum(?<![\w$]enum))[ \t]+(?P<name>[A-Za-z_$][\w$]*)[ \t]*(?::[^=\n{]+)?"
        r"(?:=[ \t]*(?:Object\.freeze[ \t]*\([ \t]*)?)?\{"
    ),
)

# ``NAME = <expr>`` at any indentation, RHS to end of line. A name with a
# lower-case letter needs whitespace around ``=``, which excludes the usual
# unspaced keyword argument on its own line (``url=str(resp.url),``) that
# otherwise reads as a second assignment and retires the very name being
# folded. An upper-case name is a constant by convention and may be unspaced
# (``EXCHANGE='robot-shop'``). A line after one ending in an open bracket or a
# comma continues a call or literal, so it assigns nothing. ``self.X = <expr>``
# folds ``self.X`` alone; one that does not settle, or whose ``X`` is also
# assigned bare, refuses ``self.X`` and leaves the bare ``X`` as it was.
# ``self.X`` and ``cls.X`` otherwise read the class attribute ``X``.
PYTHON_SYNTAX = StringSyntax(
    prefixes="fFrRbBuU",
    template_prefixes="f",
    interpolation=_BRACE_INTERP_RE,
    refuse=_ESCAPED_BRACE_RE,
    refuse_prefixes="b",
    format_method=".format",
    placeholder=_BRACE_PLACEHOLDER_RE,
    concat="+",
    assignment=re.compile(
        r"^(?<![(\[{,]\n)[ \t]*(?P<own>(?:self|cls)\.)?"
        r"(?P<name>[A-Z_][A-Z0-9_]*(?=[ \t]*=(?!=))|[A-Za-z_]\w*(?=(?:[ \t]*:[^=\n]+)?[ \t]+=[ \t]))"
        r"(?:[ \t]*:[^=\n]+)?[ \t]*=[ \t]*(?P<rhs>.*)$",
        re.MULTILINE,
    ),
    self_prefixes=("self.", "cls."),
)

RUST_SYNTAX = StringSyntax(
    quotes='"',
    format_heads=("format!",),
    placeholder=_BRACE_PLACEHOLDER_RE,
)

# No `assignment`: a C# name is folded only where a dialect checks it is a
# field (see `http/csharp_http.py`), never by file-wide single assignment.
CSHARP_SYNTAX = StringSyntax(
    quotes='"',
    prefixes="$@",
    template_prefixes="$",
    interpolation=_BRACE_INTERP_RE,
    refuse=_ESCAPED_BRACE_RE,
    # `new(...)` is target-typed: `Uri BaseAddress = new("http://x/")`.
    unwrap_heads=("new Uri", "new"),
    # `new Uri(baseUri, "items")`, Flurl's `Url.Combine`, and the `CombineUri`
    # helper eShop-style clients define. Ceiling: a helper is known by name only;
    # reading a same-repo helper's body is the upgrade if other names turn up.
    join_heads=("new Uri", "Url.Combine", "UriHelper.CombineUri", "CombineUri"),
    concat="+",
)

GO_SYNTAX = StringSyntax(
    quotes='"`',
    format_heads=("fmt.Sprintf",),
    placeholder=_C_FORMAT_PLACEHOLDER_RE,
    concat="+",
    assignment=re.compile(
        r"^[ \t]*(?:(?:const|var)[ \t]+)?(?P<name>[A-Za-z_]\w*)[ \t]*:?=[ \t]*(?P<rhs>[^\n]+)$",
        re.MULTILINE,
    ),
)

RUBY_SYNTAX = StringSyntax(
    template_quotes='"',
    interpolation=re.compile(r"#\{([^{}]+)\}"),
    unwrap_heads=("URI.parse", "URI"),
    concat="+",
    assignment=re.compile(
        r"^[ \t]*(?P<name>[A-Za-z_]\w*)[ \t]*=[ \t]*(?P<rhs>[^\n]+)$", re.MULTILINE
    ),
    assignment_strip=re.compile(r"\.freeze$"),
)

JAVA_SYNTAX = StringSyntax(
    quotes='"',
    format_heads=("String.format",),
    placeholder=_C_FORMAT_PLACEHOLDER_RE,
    unwrap_heads=("URI.create", "new URI", "new URL", "URI", "HttpUrl.parse"),
    concat="+",
    assignment=re.compile(
        r"(?<![=!<>.\w])(?P<name>[A-Za-z_]\w*)[ \t]*=(?!=)[ \t]*(?P<rhs>[^;\n]+);"
    ),
)

# Apex: `'` is the only quote and nothing interpolates. Ceiling: a constant is
# looked up in the case it is written, though Apex names are case-insensitive.
APEX_SYNTAX = StringSyntax(
    quotes="'",
    concat="+",
    assignment=JAVA_SYNTAX.assignment,
)

KOTLIN_SYNTAX = StringSyntax(
    quotes='"',
    template_quotes='"',
    interpolation=re.compile(r"\$\{([^{}]+)\}|\$([A-Za-z_]\w*)"),
    unwrap_heads=("Url", "URI.create", "URI"),
    concat="+",
    assignment=re.compile(
        r"\b(?:val|var)[ \t]+(?P<name>[A-Za-z_]\w*)(?:[ \t]*:[ \t]*[\w<>?]+)?[ \t]*=[ \t]*(?P<rhs>[^\n]+)$",
        re.MULTILINE,
    ),
)

PHP_SYNTAX = StringSyntax(
    template_quotes='"',
    interpolation=re.compile(r"\{\$([^{}]+)\}|\$\{([^{}]+)\}|\$([A-Za-z_]\w*(?:->[A-Za-z_]\w*)?)"),
    concat=".",
    assignment=re.compile(
        r"(?:\bconst[ \t]+|\$)(?P<name>[A-Za-z_]\w*)[ \t]*=(?!=)[ \t]*(?P<rhs>[^;\n]+);"
    ),
    self_prefixes=("self::", "static::"),
)

_SYNTAX_BY_LANGUAGE: tuple[tuple[frozenset[str], StringSyntax], ...] = (
    (JS_TS, JS_SYNTAX),
    (PYTHON, PYTHON_SYNTAX),
    (JAVA, JAVA_SYNTAX),
    (KOTLIN, KOTLIN_SYNTAX),
    (GO, GO_SYNTAX),
    (RUBY, RUBY_SYNTAX),
    (PHP, PHP_SYNTAX),
    (CSHARP, CSHARP_SYNTAX),
    (RUST, RUST_SYNTAX),
)


def syntax_for_suffix(suffix: str) -> StringSyntax | None:
    """The syntax table for a file extension, or ``None`` for a language without one."""
    for extensions, syntax in _SYNTAX_BY_LANGUAGE:
        if suffix in extensions:
            return syntax
    return None


__all__ = [
    "APEX_SYNTAX",
    "COMMENTS_RE",
    "CSHARP_SYNTAX",
    "ENV_HOLE",
    "ENV_READ_RE",
    "FALLBACK_OP_RE",
    "GO_SYNTAX",
    "JAVA_SYNTAX",
    "JS_SYNTAX",
    "KOTLIN_SYNTAX",
    "NAME_RE",
    "PHP_SYNTAX",
    "PYTHON_SYNTAX",
    "RUBY_SYNTAX",
    "RUST_SYNTAX",
    "SCAN_LIMIT",
    "Arg",
    "ClassFields",
    "Fallback",
    "StringSyntax",
    "call_arguments",
    "constants_at",
    "enclosing_local",
    "fallback",
    "fallback_operands",
    "inline_names",
    "js_bound_names",
    "js_class_fields",
    "js_first_parameter_scope",
    "js_local_value",
    "literal_span",
    "map_entry",
    "match_paren",
    "object_members",
    "on_comment_line",
    "resolve_argument",
    "resolve_string",
    "select_argument",
    "setting_of",
    "setting_text",
    "split_first_arg",
    "split_top_level",
    "string_constants",
    "syntax_for_suffix",
    "unescape_backslashes",
    "url_on_base",
]
