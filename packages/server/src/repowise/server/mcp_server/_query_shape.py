"""How ``search_codebase`` reads a query's shape, and its relevance constants.

Stdlib only at import time: no database session, no MCP tool registry, so a
caller can reuse the routing without loading either. The language registry is
imported on the first extension check, not at import.
"""

from __future__ import annotations

import os.path
import re
from collections.abc import Container, Sequence
from functools import cache
from typing import Any

from repowise.core.stack_trace import parse_trace


@cache
def _code_exts() -> frozenset[str]:
    from repowise.core.ingestion.languages.registry import REGISTRY

    return REGISTRY.all_code_extensions()


# Words that mark a string as a natural-language question rather than a path.
# Keep this small — false positives here send genuine paths to the NL branch,
# which is harmless (path lookup also runs as a fallback) but slower.
_NL_QUESTION_TOKENS = frozenset(
    {
        "why",
        "how",
        "what",
        "when",
        "where",
        "who",
        "which",
        "should",
        "can",
        "does",
        "do",
        "is",
        "are",
        "was",
        "were",
    }
)


# Code punctuation a real path almost never carries: a call, a decorator
# argument, a keyword argument or an annotation. ``mode="path"`` still reaches
# such a path when someone really means one.
_CODE_PUNCT_CHARS = '("{='
# npm-scoped paths (``@angular/core/src/x.ts``) lead with ``@`` but are paths.
_SCOPED_PACKAGE = re.compile(r"^@[\w.-]+/[\w.-]+")
# Next.js route groups (``app/(auth)/page.tsx``) carry parentheses legitimately.
_ROUTE_GROUP = re.compile(r"[/\\]\([\w.-]+\)(?=[/\\])")


def _has_code_punctuation(stripped: str) -> bool:
    """A whitespace-free string shaped like code (``f(x)``, ``@dec``, ``k="v"``)."""
    probe = _ROUTE_GROUP.sub("/", stripped)
    if any(ch in probe for ch in _CODE_PUNCT_CHARS):
        return True
    return stripped.startswith("@") and not _SCOPED_PACKAGE.match(stripped)


def _is_path(query: str) -> bool:
    """Heuristic: does this string look like a file or module path?

    Natural-language questions take precedence over the slash heuristic
    because phrases like "two-phase plan/apply flow" or "client/server
    boundary" contain a slash without being paths. We treat anything with
    a question mark, that starts with a question word, or that has 4+
    whitespace-separated tokens including a question word, as NL.
    """
    stripped = query.strip()
    if not stripped:
        return False

    # Trailing "?" is an unambiguous NL signal.
    if stripped.endswith("?"):
        return False

    tokens = stripped.split()

    # First token is a question word → NL.
    if tokens and tokens[0].lower().rstrip(",.;:") in _NL_QUESTION_TOKENS:
        return False

    # Sentence-shaped input (multiple words including a question word) → NL.
    if len(tokens) >= 4 and any(t.lower().rstrip(",.;:") in _NL_QUESTION_TOKENS for t in tokens):
        return False

    # A path can't contain whitespace.
    if any(ch.isspace() for ch in stripped):
        return False

    # A call, decorator or keyword argument is code, even with a "/" inside.
    if _has_code_punctuation(stripped):
        return False

    if "/" in stripped or "\\" in stripped:
        return True
    _, ext = os.path.splitext(stripped)
    return ext in _code_exts()


_TOKEN_EDGE_CHARS = "`'\"()[]{},;?!"
# ``:12``, ``:12-20``, or an editor's ``:12:5`` (line, then column).
_LINE_SUFFIX_RE = re.compile(r":\d+(?::\d+)?(?:-\d+(?::\d+)?)?$")


def path_tokens(query: str, paths: Sequence[str] = ()) -> list[str]:
    """The words of ``query`` that read as paths. ``services/x.py register
    hotkey`` -> ``[services/x.py]``.

    A word with a code file extension counts. A ``/`` or ``\\`` word without
    one counts only when it is a run of whole segments of one of ``paths``, so
    ``and/or`` does not. URLs never count; a ``::member`` or ``:line`` suffix
    is dropped.
    """
    out: list[str] = []
    for raw in query.split():
        if "://" in raw:
            continue
        token = raw.strip(_TOKEN_EDGE_CHARS).split("::", 1)[0].rstrip(".:")
        token = _LINE_SUFFIX_RE.sub("", token)
        if _has_code_extension(token) or (
            ("/" in token or "\\" in token) and _names_indexed_segments(token, paths)
        ):
            out.append(token)
    return out


def _has_code_extension(token: str) -> bool:
    """``plugin.go``, ``x.py``: a file name, not a dotted symbol name."""
    return os.path.splitext(token)[1].lower() in _code_exts()


def _names_indexed_segments(token: str, paths: Sequence[str]) -> bool:
    norm = token.lower().replace("\\", "/").removeprefix("./").strip("/")
    if not norm:
        return False
    needle = f"/{norm}/"
    return any(needle in f"/{path.lower()}/" for path in paths)


def _qual_norm(name: str | None) -> str:
    """Normalize a qualified name's separators (``::``/``/`` -> ``.``), lowered."""
    s = name or ""
    for sep in ("::", "/"):
        s = s.replace(sep, ".")
    return s.lower()


# Pure-identifier pattern: a single bareword that looks like a code symbol
# (no spaces, no punctuation other than _/.). These are almost always
# better handled by Grep than by semantic search — vector embeddings of a
# bare ``getCurrentUser`` quickly drift to thematically-similar but
# textually-distant pages, while Grep would have found the literal usage
# in milliseconds. We hint to Grep but still run the search so callers
# that genuinely want fuzzy symbol search are not blocked.
_IDENT_QUERY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]{1,29}$")


def _canonical_symbol_query(query: str) -> tuple[str, str] | None:
    """Return ``(path, symbol)`` for an exact canonical ``path::Symbol`` query."""
    stripped = query.strip().replace("\\", "/")
    if "::" not in stripped:
        return None
    path, symbol = stripped.rsplit("::", 1)
    if not path or not symbol or "/" not in path:
        return None
    return path, symbol


def _looks_like_exact_token(query: str) -> bool:
    """True when the query is a single identifier-shaped token best served by Grep."""
    stripped = query.strip()
    if not stripped or " " in stripped:
        return False
    return bool(_IDENT_QUERY_RE.match(stripped))


# Identifier-shaped tokens inside a longer query: snake_case of any casing
# (≥1 underscore, incl. _UPPER_SNAKE constants) or CamelCase (≥2 humps).
# Plain English words never match.
_IDENT_TOKEN_RE = re.compile(
    r"\b(?:_*[A-Za-z0-9]+_[A-Za-z0-9_]+|[A-Z][A-Za-z0-9_]+)"
    r"(?:\.[A-Za-z_][A-Za-z0-9_]*)+\b"
    r"|\b(?:_*[A-Za-z0-9]+_[A-Za-z0-9_]+|[A-Z][a-z][a-z0-9]*(?:[A-Z][a-z0-9]+)+)\b"
)


# Every word, dotted chains kept whole. Which of them are identifiers is
# decided against the symbol table (``_embedded_identifiers`` with ``names``),
# not by shape: shape alone misses ``proxyExecute`` and ``OpenAIProvider`` and
# takes ``TypeScript``.
_WORD_CHAIN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*")


def _identifier_shaped(token: str) -> bool:
    """At least 3 chars with a capital, an underscore or a digit. Plain
    lowercase words (``method``, ``class``) name symbols too broadly to count."""
    return len(token) >= 3 and ("_" in token or any(ch.isupper() or ch.isdigit() for ch in token))


def _folds_case(token: str) -> bool:
    """Whether a case-insensitive match may stand for ``token``.

    Mixed case past the first letter, or an underscore. A sentence-initial
    ``Where`` or an all-caps ``API`` would otherwise fold onto a lowercase
    ``where`` or ``api`` symbol, which the question never named.
    """
    body = token.strip("_")
    return "_" in body or (
        any(ch.islower() for ch in body) and any(ch.isupper() for ch in body[1:])
    )


def _names_symbol(token: str, names: Container[str]) -> bool:
    """Case-sensitive first, then case-insensitive where ``_folds_case`` allows;
    a dotted token also counts when its last part names a symbol. A file name
    (``call_resolver.py``) names a file: its extension is never a symbol."""
    if token in names or (_folds_case(token) and token.lower() in names):
        return True
    return (
        "." in token
        and not _has_code_extension(token)
        and _names_symbol(token.rsplit(".", 1)[1], names)
    )


def _embedded_identifiers(query: str, names: Container[str] | None = None) -> list[str]:
    """Identifier tokens carried inside a natural-language query.

    Without ``names``: the shape regex alone. With ``names`` (the indexed
    symbol names), a token counts when it names at least one of them, or the
    last part of a dotted token does: ``executeWithTool`` and
    ``client.proxyExecute`` count when indexed, ``TypeScript`` does not unless
    a symbol carries that name. A token no prose word fits
    (``_looks_like_code_name``) counts even unindexed, so a search can say it
    does not exist. ``names`` is tested for the token, then for its lowered
    form, so a container that also answers for each name's lowered spelling
    gets the case-insensitive leg. A one-hump word (``Add``, ``API``) is also
    an English word, so it counts only in code context (``_in_code_context``);
    all-caps constants (``DEBUG``, ``TIMEOUT``) included.
    """
    if names is None:
        return _IDENT_TOKEN_RE.findall(query)
    if parts := alternation_parts(query):
        # Each part of ``a|b`` is a name on its own, never prose.
        return [
            p
            for p in parts[:_MAX_ALTERNATIVES]
            if _WORD_CHAIN_RE.fullmatch(p) and (_looks_like_code_name(p) or _names_symbol(p, names))
        ]
    return [
        m.group()
        for m in _name_token_matches(query)
        if _looks_like_code_name(m.group())
        or (
            _names_symbol(m.group(), names)
            and (not _one_hump(m.group()) or _in_code_context(query, m))
        )
    ]


def _unmistakably_code(token: str) -> bool:
    """Dotted, snake_case, a digit, or a capital past the first letter beside
    a lowercase one. ``Config`` and ``Result`` are English words too."""
    if "." in token:
        return True
    body = token.strip("_")
    if "_" in body or any(ch.isdigit() for ch in body):
        return True
    return any(ch.islower() for ch in body) and any(ch.isupper() for ch in body[1:])


def is_plain_word(query: str) -> bool:
    """One word (``routing``, ``API``) that reads as a topic as much as a name.
    ``foo_bar`` or ``getUser`` can only be a name."""
    return (
        _looks_like_exact_token(query)
        and "_" not in query
        and not _unmistakably_code(query.strip())
    )


_SENTENCE_END_RE = re.compile(r"(?<=[.?!])\s+|\n+")
_ASKS_RE = re.compile(r"\b(?:what|how|where|when|why|who|which|does|do|is|are)\b", re.IGNORECASE)
#: What brings a name in, before it: the name is not expected to exist yet.
_BRINGS_IN_RE = re.compile(
    r"\b(?:add(?:s|ed|ing)?|new|(?:chang|creat|declar|defin|expos|introduc|implement|mak|nam|"
    r"register|replac|renam|support|writ|build)(?:e?s|e?d|e|ing|ten)?)\b",
    re.IGNORECASE,
)
#: Says what the code should become, wherever it stands.
_PROPOSES_RE = re.compile(r"\b(?:should|could|let'?s|need\w*|want\w*)\b", re.IGNORECASE)
_QUOTED_RE = re.compile(r"""`[^`]*`|"[^"]*"|(?<!\w)'[^']*'(?!\w)""")


def asks_about_name(question: str, name: str) -> bool:
    """Whether a sentence of *question* asks what existing code *name* does.

    A name inside a pasted path, log line or placeholder (``src/x9f2/a.py``,
    ``\\nByte``), a hash, and a name the sentence wants to bring in are not asked about.
    """
    if not re.search(r"[a-z][A-Z]|[A-Za-z]_[A-Za-z]", name) or re.fullmatch(r"[0-9a-fA-F]+", name):
        return False
    written = re.compile(rf"(?:^|[\s(\"'`]){re.escape(name)}(?:\(\))?(?=$|[\s)\"'`,;?!]|\.(?:\s|$)|'s\b)")
    # Several quoted words are a log line, a command or an error text.
    question = _QUOTED_RE.sub(lambda m: " " if len(m[0].split()) > 1 else m[0], question)
    return any(
        (at := written.search(sentence))
        and _ASKS_RE.search(sentence, 0, at.start())
        and not _BRINGS_IN_RE.search(sentence, 0, at.start())
        and not _PROPOSES_RE.search(sentence)
        for sentence in _SENTENCE_END_RE.split(question)
    )


def defined_identifiers(query: str, names: Container[str]) -> list[str]:
    """Code-shaped tokens of ``query`` (``_unmistakably_code``) that name an
    indexed symbol. ``names`` as for ``_embedded_identifiers``."""
    return [
        t
        for t in _embedded_identifiers(query, names)
        if _unmistakably_code(t) and _names_symbol(t, names)
    ]


def is_issue_shaped(query: str, names: Container[str], frames: list | None = None) -> bool:
    """Whether ``query`` pastes a stack trace or names an identifier the index
    defines. ``frames`` is ``parse_trace(query)`` when the caller already has it."""
    if frames is None:
        frames = parse_trace(query)
    return bool(frames) or bool(defined_identifiers(query, names))


def _name_token_matches(query: str) -> list[re.Match[str]]:
    """Words that could name a symbol: identifier-shaped, or dotted chains."""
    return [
        m
        for m in _WORD_CHAIN_RE.finditer(query)
        if "." in m.group() or _identifier_shaped(m.group())
    ]


def _name_tokens(query: str) -> list[str]:
    return [m.group() for m in _name_token_matches(query)]


def _one_hump(token: str) -> bool:
    """``Add``, ``Client``, ``API``: letters only, one capitalised hump. Go
    exports plain English words, so prose (``Add support for``) names them."""
    return token.isalpha() and len(_CAMEL_HUMP_RE.findall(token)) == 1


_CALLED_RE = re.compile(r"\(|::")  # no space: "Add (optional) support" is prose
_ASKS_AFTER_RE = re.compile(
    r"^\s*(?:where\s+is|where's|where\s+are|what\s+does|how\s+is|how\s+does|how\s+do)\s+(?:the\s+)?$",
    re.IGNORECASE,
)
_LOOKUP_VERB_RE = re.compile(r"\b(?:find|show|open|locate)\s+$", re.IGNORECASE)
_BARE_LEAD_RE = re.compile(r"^\s*(?:the\s+)?$", re.IGNORECASE)
_KIND_TAIL_RE = re.compile(
    r"\s+(?:class|struct|interface|trait|function|method|type|enum)\W*$", re.IGNORECASE
)


def _in_code_context(query: str, m: re.Match[str]) -> bool:
    """Code syntax around the word (backtick span, ``Add(``, ``Client::new``),
    or a short lookup frame (``where is Session``, ``find Config``,
    ``the Router struct``). Issue prose ("Add support for", "Add type
    annotations") fits none. Dotted chains never get here."""
    before, after = query[: m.start()], query[m.end() :]
    if before.count("`") % 2 or before.endswith("::") or _CALLED_RE.match(after):
        return True
    if _ASKS_AFTER_RE.match(before):
        return True
    if len(query.split()) > 3:
        return False
    return bool(
        _LOOKUP_VERB_RE.search(before) or (_BARE_LEAD_RE.match(before) and _KIND_TAIL_RE.match(after))
    )


def _name_lookup_keys(query: str) -> set[str]:
    """Lowered names ``_embedded_identifiers`` may test for ``query``, so a
    caller loads only these rows of the symbol table."""
    return {
        t.rsplit(".", 1)[-1].lower() for t in _name_tokens(query) if not _has_code_extension(t)
    }


_CAMEL_HUMP_RE = re.compile(r"[A-Z]+(?![a-z])|[A-Z][a-z0-9]*|[a-z0-9]+")
_LOWER_CAMEL_RE = re.compile(r"[a-z]{2,}[a-z0-9]*[A-Z][a-z]")


def _looks_like_code_name(token: str) -> bool:
    """Shaped so no prose word or product name fits it.

    snake_case, lowerCamel (``proxyExecute``), or three or more capitalised
    humps (``AnthropicStreamingAdapter``). ``TypeScript``, ``GitHub``,
    ``iPhone`` and ``macOS`` do not fit, so a name like them that matches no
    symbol never reads as "that symbol does not exist".
    """
    if not _WORD_CHAIN_RE.fullmatch(token):
        return False  # prose around a name ("AuthService login") is not one name
    leaf = token.rsplit(".", 1)[-1].strip("_")
    if "_" in leaf or _LOWER_CAMEL_RE.match(leaf):
        return True
    return leaf[:1].isupper() and len(_CAMEL_HUMP_RE.findall(leaf)) >= 3


def _names_a_path(token: str, paths: list[str]) -> bool:
    """Whether ``token``'s last dotted part is a directory or file stem among
    ``paths``: a module the question names, which no symbol table carries."""
    leaf = token.rsplit(".", 1)[-1]
    return any(leaf == seg.split(".", 1)[0] for path in paths for seg in path.split("/"))


# The label and score ceiling on the pages a search returns for a named
# symbol that is not indexed: they answer the prose around the name at best.
NOT_THE_NAMED_SYMBOL = "related, not the named symbol"
_NOT_THE_NAMED_SYMBOL_CEILING = 0.45


def _mark_not_the_named_symbol(items: list[dict]) -> None:
    """Label ``items`` as related to the question, not the missing symbol, and
    hold their scores under the 0.5 an agent would trust.

    ``relevance_score`` (what ranks and what clients read) is scaled so the
    best item sits at the ceiling, keeping the order; ``confidence_score`` is
    capped where present.
    """
    top = max((item.get("relevance_score") or 0.0 for item in items), default=0.0)
    scale = min(1.0, _NOT_THE_NAMED_SYMBOL_CEILING / top) if top else 1.0
    for item in items:
        item["relation"] = NOT_THE_NAMED_SYMBOL
        if item.get("relevance_score"):
            item["relevance_score"] = round(item["relevance_score"] * scale, 4)
        if "confidence_score" in item:
            item["confidence_score"] = min(item["confidence_score"], _NOT_THE_NAMED_SYMBOL_CEILING)


def _identifier_candidates(query: str, mode: str, names: Container[str] | None = None) -> list[str]:
    """Identifier tokens the query is asking after, for the exact-match signal.

    A single-token query IS the identifier (symbol mode); a natural-language
    query carrying identifiers (hybrid mode) exposes them the same way
    ``_resolve_mode`` used to route here. Concept/path queries name none.
    ``names`` validates the hybrid tokens (see ``_embedded_identifiers``).
    """
    if mode == "symbol":
        q = query.strip()
        canonical = _canonical_symbol_query(q)
        return [q, canonical[1]] if canonical else ([q] if q else [])
    if mode == "hybrid":
        return _embedded_identifiers(query, names)
    return []


def _qualified_name_matches(qn: str, wanted: set[str]) -> bool:
    if not qn:
        return False
    if qn in wanted:
        return True
    return any("." in candidate and qn.endswith(f".{candidate}") for candidate in wanted)


def _symbol_matches_name(item: dict, wanted: set[str]) -> bool:
    symbol_id = (item.get("symbol_id") or "").strip().lower().replace("\\", "/")
    if symbol_id and symbol_id in wanted:
        return True
    name = (item.get("name") or "").strip().lower()
    if name and name in wanted:
        return True
    return _qualified_name_matches(_qual_norm(item.get("qualified_name")), wanted)


def _has_exact_symbol(candidates: list[str], symbols: list[dict]) -> bool:
    """True when some returned symbol's name/qualified-name equals a candidate.

    Reuses the scorer's separator-normalisation so an agent's ``Class.method``
    matches a ``Class::method`` qualified_name in the index. This is the score
    cliff made explicit: an exact hit and a fuzzy neighbour look identical in
    the result list otherwise, and the agent anchors on whatever ranks first.
    """
    if not candidates or not symbols:
        return False
    wanted = {c.strip().lower() for c in candidates if c.strip()}
    wanted |= {_qual_norm(c) for c in candidates if c.strip()}
    return any(_symbol_matches_name(symbol, wanted) for symbol in symbols)


_MAX_ALTERNATIVES = 8
# Regex syntax a plain identifier, path or sentence never carries: an escaped
# punctuation mark, an escape class before a quantifier or at a word edge, a
# wildcard run, a character class (a range, a negation or an escape: ``[id]``
# is a Next.js route segment), an anchor, a non-capturing group or a count.
# ``\s`` before a letter is a Windows path segment (``packages\server``).
_REGEX_SYNTAX = re.compile(
    r"\\[().\[\]{}|*+?^$]"
    r"|\\[sSdDwW](?:[*+?{)|\\]|$)"
    r"|\\b(?![A-Za-z])|^\\b"
    r"|\.[*+]"
    r"|\[\^[^\]]+\]|\[[^\]\s]*(?:\w-\w|\\)[^\]\s]*\]"
    r"|^\^|(?<!\\)\$$"
    r"|\(\?:"
    r"|\{\d+(?:,\d*)?\}"
)
# One outer group or word-boundary wrapper around an alternation: ``\b(a|b)\b``.
_ALT_WRAPPER = re.compile(r"^\^?(?:\\b)?\((?:\?:)?(?P<body>[^()]*)\)(?:\\b)?\$?$")
_REGEX_META = frozenset("\\^$*+?()[]{}|")


def _unescape_literal(part: str) -> str | None:
    """*part* as the literal text it matches, or ``None`` when it uses regex syntax.

    A bare ``.`` is read as a dot, as agents mean it in ``config.yaml|setup.py``.
    """
    out: list[str] = []
    i = 0
    while i < len(part):
        ch = part[i]
        if ch == "\\":
            if i + 1 >= len(part) or part[i + 1].isalnum():
                return None
            out.append(part[i + 1])
            i += 2
            continue
        if ch in _REGEX_META:
            return None
        out.append(ch)
        i += 1
    return "".join(out)


def alternation_parts(query: str) -> list[str] | None:
    """The distinct literal alternatives of an ``a|b|c`` query (grep's most
    common shape), else ``None``. A caller searches at most
    ``_MAX_ALTERNATIVES`` of them and says so when there were more.

    An outer group or ``\\b`` wrapper is dropped; ``\\.`` and ``\\(`` read as
    the character. A part using other regex syntax makes the query a regex.
    """
    q = query.strip()
    if "|" not in q or "\n" in q or "||" in q:
        return None
    if m := _ALT_WRAPPER.match(q):
        q = m.group("body")
    elif q.startswith("\\b") and q.endswith("\\b") and "(" not in q:
        q = q[2:-2]
    parts = [_unescape_literal(p.strip()) for p in re.split(r"(?<!\\)\|", q)]
    if len(parts) < 2 or not all(parts):
        return None
    return list(dict.fromkeys(p for p in parts if p))


def _nested_repeat(items: Any) -> bool:
    """Whether a parsed pattern repeats something that itself repeats or
    branches (``(a+)+``, ``(a|aa)+``), the shapes that backtrack without bound."""
    from re import _constants as c  # type: ignore[attr-defined]

    repeats = (c.MAX_REPEAT, c.MIN_REPEAT, getattr(c, "POSSESSIVE_REPEAT", c.MAX_REPEAT))

    def walk(seq: Any, under_repeat: bool) -> bool:
        for op, av in seq:
            repeat = op in repeats
            if under_repeat and (repeat or op is c.BRANCH):
                return True
            children = (
                [av[2]] if repeat else [av[-1]] if op is c.SUBPATTERN else av[1] if op is c.BRANCH else []
            )
            if any(walk(child, under_repeat or repeat) for child in children):
                return True
        return False

    return walk(items, False)


def regex_query(query: str) -> re.Pattern[str] | None:
    """The compiled pattern for a query written as a regex, else ``None``.

    Only a one-line query carrying unmistakable regex syntax counts, and only
    one that compiles and cannot backtrack without bound.
    """
    q = query.strip()
    if not q or "\n" in q or not _REGEX_SYNTAX.search(q) or _WINDOWS_PATH.match(q):
        return None
    try:
        from re import _parser  # type: ignore[attr-defined]

        if _nested_repeat(_parser.parse(q)):
            return None
        # Searched one line at a time, as grep reads it.
        return re.compile(q)
    except (re.error, ImportError, RecursionError, OverflowError):
        return None


# Two or more backslash-separated segments of 2+ characters and no regex-only
# character: ``src\.github\workflows`` is a Windows path though ``\.`` is an
# escape; ``\bfoo\b`` is not (its last segment is one letter).
_WINDOWS_PATH = re.compile(r"^[\w.-]*(?:\\[\w.-]{2,}){2,}$")


def _re_internals() -> tuple[Any, Any]:
    """Return CPython's internal ``(re._constants, re._parser)`` modules."""
    import importlib

    return importlib.import_module("re._constants"), importlib.import_module("re._parser")


def _longest_literal(items: Any) -> str | None:
    """The longest printable, UTF-8-encodable run of 3+ plain characters
    unconditionally required by *items*.

    Walks top-level items and unconditional non-case-insensitive groups;
    anything inside a branch, repeat, lookaround, or character class breaks
    the run so optional text never counts.
    """
    c, _ = _re_internals()
    best = run = ""

    def walk(seq: Any) -> None:
        nonlocal best, run
        for op, av in seq:
            if op is c.LITERAL:
                run += chr(av)
                if len(run) > len(best):
                    best = run
            elif op is c.SUBPATTERN and not (av[1] & re.IGNORECASE):
                walk(av[3])
            else:
                run = ""

    walk(items)
    # A line never holds a newline, and a lone surrogate has no bytes to find.
    if len(best) < 3 or not best.isprintable():
        return None
    try:
        best.encode("utf-8")
    except UnicodeEncodeError:
        return None
    return best


def required_literal(pattern: re.Pattern[str]) -> str | None:
    """The longest run of plain characters every match contains, 3 or more long.

    Read off the top level of the parsed pattern, so text inside a branch, an
    optional group or a repeat never counts. ``None`` for a case-insensitive
    pattern: a byte search for one spelling would miss the others.
    """
    if pattern.flags & re.IGNORECASE:
        return None
    _, parser = _re_internals()
    return _longest_literal(parser.parse(pattern.pattern))


def _skip_char_class(text: str, start: int) -> int:
    """Advance from ``text[start] == '['`` past the closing ``']'``."""
    i = start + 1
    if i < len(text) and text[i] == "^":
        i += 1
    if i < len(text) and text[i] == "]":
        i += 1
    while i < len(text):
        ch = text[i]
        if ch == "\\" and i + 1 < len(text):
            i += 2
            continue
        i += 1
        if ch == "]":
            break
    return i


def _split_top_level_pipes(text: str) -> list[str]:
    """Split *text* on unescaped ``|`` at parenthesis depth 0 outside ``[...]``."""
    parts: list[str] = []
    start = depth = i = 0
    while i < len(text):
        ch = text[i]
        if ch == "\\" and i + 1 < len(text):
            i += 2
            continue
        if ch == "[":
            i = _skip_char_class(text, i)
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        elif ch == "|" and depth == 0:
            parts.append(text[start:i])
            start = i + 1
        i += 1
    parts.append(text[start:])
    return parts


_LEADING_FLAGS = re.compile(r"^\(\?[aiLmsux-]+(?:\))")
_LEADING_ANCHOR = re.compile(r"^(?:\^|\\[AbBZ])")
_TRAILING_ANCHOR = re.compile(r"(?<!\\)(?:\$|\\[bBZ])$")
_GROUP_PREFIX = re.compile(r"^\((?:\?(?:P<[^>]+>|[aiLmsux-]*:))?")


def _strip_outer_anchors(text: str) -> str:
    """Strip leading inline global flags and outer anchors from *text*."""
    s = text
    while m := _LEADING_FLAGS.match(s):
        s = s[m.end() :]
    while m := _LEADING_ANCHOR.match(s):
        s = s[m.end() :]
    while m := _TRAILING_ANCHOR.search(s):
        s = s[: m.start()]
    return s


def _matching_close_paren(text: str) -> int:
    """Index of the ``')'`` matching ``text[0] == '('``, or ``-1``."""
    depth = i = 0
    while i < len(text):
        ch = text[i]
        if ch == "\\" and i + 1 < len(text):
            i += 2
            continue
        if ch == "[":
            i = _skip_char_class(text, i)
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def _unwrap_outer_group(text: str) -> str | None:
    """Strip outer anchors and one balanced enclosing group around *text*, if any."""
    s = _strip_outer_anchors(text)
    if not s.startswith("(") or _matching_close_paren(s) != len(s) - 1:
        return None
    m = _GROUP_PREFIX.match(s)
    return s[m.end() : -1] if m else None


def _extract_branch_texts(pattern_text: str, count: int) -> list[str]:
    """The raw source text of each branch in a top-level alternation."""
    cur = pattern_text
    for _ in range(4):
        parts = _split_top_level_pipes(cur)
        if len(parts) == count:
            return parts
        if len(parts) != 1:
            break
        unwrapped = _unwrap_outer_group(cur)
        if unwrapped is None:
            break
        cur = unwrapped
    return [f"branch {i + 1}" for i in range(count)]


def _unwrap_ast_items(items: list[Any], c: Any) -> list[Any]:
    """Strip outer anchors and single unconditional non-IGNORECASE groups."""
    cur = items
    while True:
        while cur and cur[0][0] is c.AT:
            cur = cur[1:]
        while cur and cur[-1][0] is c.AT:
            cur = cur[:-1]
        if len(cur) == 1 and cur[0][0] is c.SUBPATTERN and not (cur[0][1][1] & re.IGNORECASE):
            cur = list(cur[0][1][3])
            continue
        return cur


def branch_literals(pattern: re.Pattern[str]) -> list[tuple[str, str | None]] | None:
    """``[(branch_text, required_literal), ...]`` when *pattern*'s top level is
    an alternation, else ``None``.

    Each branch's literal is read with the same rule as :func:`required_literal`,
    including any common prefix/suffix ``re._parser`` factored outside the
    ``BRANCH`` node. ``None`` for a case-insensitive pattern or a pattern whose
    top level is not a single alternation.
    """
    if pattern.flags & re.IGNORECASE:
        return None
    c, parser = _re_internals()
    items = _unwrap_ast_items(list(parser.parse(pattern.pattern)), c)
    branch_indices = [i for i, (op, _av) in enumerate(items) if op is c.BRANCH]
    if len(branch_indices) != 1:
        return None
    idx = branch_indices[0]
    prefix, branches, suffix = items[:idx], items[idx][1][1], items[idx + 1 :]
    if len(branches) < 2:
        return None
    texts = _extract_branch_texts(pattern.pattern, len(branches))
    return [
        (text, _longest_literal([*prefix, *branch, *suffix]))
        for text, branch in zip(texts, branches, strict=True)
    ]


def query_pattern(query: str) -> tuple[str, Any] | None:
    """``("alternation", parts)`` or ``("regex", pattern)`` for a grep-shaped query."""
    if parts := alternation_parts(query):
        return "alternation", parts
    if pattern := regex_query(query):
        return "regex", pattern
    return None


# A declaration copied from source (``class Article``, ``pub fn new(``,
# ``export interface Props``): the name after the keyword is the lookup.
_DECLARATION_RE = re.compile(
    r"^\s*(?:(?:export|pub|public|private|protected|internal|static|abstract|final|"
    r"sealed|open|async|unsafe|default|data|partial)\s+)*"
    r"(?:class|def|func|fn|function|interface|struct|type|enum|trait|impl|object|"
    r"record|protocol|module|mod|namespace|union|typedef)\s+"
    r"([A-Za-z_$][\w$]*)\s*[:({<\[.;]?\s*$"
)


def declared_name(query: str, names: Container[str]) -> str | None:
    """The indexed name a ``class Article``-shaped query declares, else None.

    Only an indexed name counts, so prose such as ``type checking`` stays a
    concept search: ``_name_lookup_keys`` never loads a plain lowercase word.
    """
    m = _DECLARATION_RE.match(query)
    return m.group(1) if m and m.group(1) in names else None


_VALID_MODES = {"auto", "concept", "symbol", "path", "hybrid"}


def _resolve_mode(query: str, mode: str | None, names: Container[str] | None = None) -> str:
    """Resolve ``mode="auto"`` to a concrete branch from the query shape.

    Explicit modes pass through. ``auto`` routes path-shaped queries to path
    search, single identifier-shaped tokens to symbol search, and queries that
    merely *carry* an identifier inside natural language to hybrid; everything
    else stays concept (the original wiki-semantic path). The routing reuses
    the exact heuristics that previously only emitted a grep_hint. With
    ``names``, only validated identifiers route to hybrid.
    """
    m = (mode or "auto").lower()
    if m not in _VALID_MODES:
        m = "auto"
    if m != "auto":
        return m
    if _canonical_symbol_query(query):
        return "symbol"
    # A grep pattern's backslashes and dots are not path separators.
    if query_pattern(query) is None and _is_path(query):
        return "path"
    if _looks_like_exact_token(query):
        return "symbol"
    if _embedded_identifiers(query, names):
        return "hybrid"
    return "concept"


# Minimum relevance score below which results are dropped. Prevents
# returning semantically unrelated pages when the corpus has no real match.
_MIN_RELEVANCE_SCORE = 0.03


# Decision records are short, dense title-statements; they win cosine
# similarity against long file-page embeddings on any query containing
# design nouns ("store", "SQLite", "cap", "prune") and crowd file pages
# out of the top ranks entirely. Down-weight them unless the query is
# why-shaped — rationale questions are get_why's territory, but a caller
# who phrases one here clearly wants the decision pages ranked honestly.
_DECISION_DOWNWEIGHT = 0.6


_WHY_SHAPED_RE = re.compile(
    r"^\s*(why|when\s+did|when\s+was|who\s+decided|who\s+chose|what\s+was\s+the\s+(reason|rationale))\b"
    r"|\b(decision|decided|rationale|adr)\b",
    re.IGNORECASE,
)


def _is_why_shaped(query: str) -> bool:
    """True when the query asks for rationale, so decision records should rank naturally."""
    return bool(_WHY_SHAPED_RE.search(query))


def _fetch_limit_for(limit: int, kind: str | None) -> int:
    """Over-fetch headroom for post-filters and decision down-weighting.

    Always over-fetch at least 3x: without headroom the down-weighting can
    only reorder a window that decision records may already fill, so file
    pages never surface. ``kind`` trims hardest (decision/module/overview
    pages all classify as "doc"), so it gets 6x — 3x was measured to leave
    zero implementation pages in the window on decision-heavy queries.
    """
    return limit * (6 if kind else 3)
