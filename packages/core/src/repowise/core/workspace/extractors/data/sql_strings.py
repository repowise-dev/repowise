"""Consumer dialect: SQL string literals embedded in application code.

Precision rules (this is where the false links would come from):

1. Only *string literals* are considered, and only ones that contain a SQL
   verb; a prose comment mentioning "from users" never matches because it is
   not inside a string carrying a verb shape.
2. When the literal parses under sqlglot, table names come from the AST (the
   high-precision path). When parsing fails (interpolation placeholders break
   the grammar), a verb-anchored regex extracts the table token instead; a name the
   literal binds with ``WITH`` is not a table on either path. The target of an
   ``INSERT``, ``UPDATE`` or ``DELETE`` is a table on the regex path, as
   PostgreSQL reads it, though a ``WITH`` binds its name; the parsed path reads
   such a target as the CTE, as SQL Server does.
3. A table token that is itself interpolated (``FROM {table}`` /
   ``FROM ${table}`` / ``FROM " + name``) is skipped: normalization rejects
   non-identifier tokens, so an interpolated target emits nothing.
4. In Java and Kotlin, JPQL queries (ORM entity-class queries in
   ``@Query(...)`` without ``nativeQuery = true``, in ``@NamedQuery`` /
   ``@NamedQueries``, and the first argument of ``createQuery(``) are skipped
   so that entity names are not extracted as tables. Native queries (e.g.
   ``@Query(..., nativeQuery = true)`` and ``createNativeQuery(``) continue
   to emit their table targets.
"""

from __future__ import annotations

import bisect
import functools
import re
from collections.abc import Iterator
from typing import TYPE_CHECKING, Any, ClassVar, NamedTuple

from repowise.core.workspace.origins import ContractOrigin
from repowise.core.workspace.sql_text import opens_statement, reads_as_sql

from ..base import ScanContext, line_at
from ..langs import CPP, CSHARP, GO, JAVA, JS_TS, KOTLIN, PHP, PYTHON, RUBY, RUST
from ..strings import match_paren, split_top_level
from .dialect import dedup_consumers
from .names import split_qualified, strip_quotes
from .rust_literals import RustUses, rust_literals

if TYPE_CHECKING:
    from sqlglot import Tokenizer

    from repowise.core.workspace.contracts import Contract

# String-literal shapes as ONE left-to-right alternation (longest delimiter
# first within the alternation). A single scan matters: whichever literal
# *starts* first consumes its full span, so a double-quoted fragment inside a
# single-quoted SQL string (``'... JOIN "user" u ...'``) stays part of that
# string instead of being lexed as its own literal. Template literals and
# verbatim strings are included; the interpolation guard (rule 3) handles
# their placeholders.
_STRING_RE = re.compile(
    r'"""(?P<t1>.*?)"""'
    r"|'''(?P<t2>.*?)'''"
    r"|`(?P<bt>[^`]*)`"
    r'|(?:\$@|@\$|@)"(?P<verb>(?:[^"]|"")*)"'
    r'|"(?P<dq>(?:[^"\\\n]|\\.)*)"'
    r"|'(?P<sq>(?:[^'\\\n]|\\.)*)'",
    re.DOTALL,
)

# Comments are tokens so each ends at its first terminator, without gap backtracking.
_CPP_TOKEN_RE = re.compile(
    r"(?P<comment>//(?:\\\r?\n|[^\n])*|/\*(?:[^*]|\*(?!/))*(?:\*/|\Z))"
    r'|(?P<invalidraw>(?<=\w)R"(?P<bad_delim>[^ ()\\\t\r\n]{0,16})'
    r'\(.*?(?:\)(?P=bad_delim)"|\Z))'
    r'|(?<!\w)(?:u8|u|U|L)?R"(?P<delim>[^ ()\\\t\r\n]{0,16})'
    r'\((?P<raw>.*?)(?P<rawend>\)(?P=delim)"|\Z)'
    r'|(?<!\w)(?:u8|u|U|L)?"(?P<string>(?:[^"\\\r\n]|\\[\s\S])*)'
    r'(?P<stringend>"|(?=\r?\n|\Z))'
    r"|(?<![\w'])(?:u8|u|U|L)?'(?:[^'\\\r\n]|\\[^\r\n]){1,4}'",
    re.DOTALL,
)
_CPP_ESCAPE_RE = re.compile(r"\\(?:\r?\n|[\\\"'nrt])")
_CPP_ESCAPES = {"\\n": "\n", "\\r": "\r", "\\t": "\t", "\\\n": "", "\\\r\n": ""}
_PRINTF_RE = re.compile(
    r"%(?:\d+\$)?[-+#]*0?(?:[1-9]\d*|\*)?(?:\.(?:\d+|\*))?"
    r"(?:hh|ll|[hljztL])?[diouxXfFeEgGaAcspn%]"
)
_CPP_WORD_RE = re.compile(r"\b(?:from|into|set)\b")
# Comments the lexer skips between adjacent literals: block comments and line comments. Both
# their length and their number are capped (real ones between literals are few and short), so a
# candidate never rescans a long comment or a long run of comment lines.
_COMMENT_CAP = 256
_CPP_GAP = rf"\s*(?:(?:/\*(?:[^*]|\*(?!/)){{0,{_COMMENT_CAP}}}\*/|//[^\n]{{0,{_COMMENT_CAP}}}\n)\s*){{0,8}}"
_CPP_START_RE = re.compile(
    r'"(?:\s|\()*?(?:select|insert|update|delete|merge|replace|with|create|explain'
    r"|truncate|call|exec|declare|set|begin|copy)\s"
    r'|"(?:select|insert|update|delete|merge|replace)"' + _CPP_GAP + r'"'
    r'|"(?:s|se|sel|sele|selec|i|in|ins|inse|inser|u|up|upd|upda|updat'
    r'|d|de|del|dele|delet|m|me|mer|merg|r|re|rep|repl|repla|replac)"' + _CPP_GAP + r'"'
    r'|"\s*(?:--\s|/\*)'
)
_CPP_TARGET_RE = re.compile(r'"[^"\r\n]*\b(?:from|into|set)\b')


def _raw_prefix_start(content: str, start: int) -> int:
    """Where the encoding prefix (``u8``, ``u``, ``U``, ``L``) of the ``r"`` at *start* begins."""
    if start >= 2 and content[start - 2 : start] == "u8":
        return start - 2
    if start and content[start - 1] in "ul":
        return start - 1
    return start


def _opens_raw(content: str, start: int) -> bool:
    """Whether the ``r"`` at *start* opens a raw literal: a valid delimiter, then ``(``, and no
    identifier character glued to its prefix."""
    opener = content.find("(", start + 2, start + 19)
    if opener == -1:
        return False
    prefix = _raw_prefix_start(content, start)
    if prefix and (content[prefix - 1].isalnum() or content[prefix - 1] == "_"):
        return False
    return not any(c.isspace() or c in ')\\"' for c in content[start + 2 : opener])


def _cpp_has_raw(content: str) -> bool:
    start = content.find('r"')
    while start != -1:
        if _opens_raw(content, start):
            return True
        start = content.find('r"', start + 2)
    return False


def _cpp_might_have_sql(content: str) -> bool:
    lowered = content.lower()
    # Escapes and line splices become spaces, as the lexer decodes them: `\nFROM` must read as a
    # word boundary, and a literal continued on the next line must read as one line.
    decoded = _CPP_ESCAPE_RE.sub(" ", lowered)
    return bool(_CPP_WORD_RE.search(decoded)) and (
        (bool(_CPP_TARGET_RE.search(decoded)) and bool(_CPP_START_RE.search(decoded)))
        or _cpp_has_raw(lowered)
    )


_CPP_COMPONENT_RE = re.compile(rf"(?:{_PRINTF_RE.pattern}|[A-Za-z_0-9])+")
_DYNAMIC_TABLE = "__repowise_dynamic_table__"
_CPP_ATTACHED_PRINTF_RE = re.compile(
    rf"(?:[A-Za-z0-9_]{_PRINTF_RE.pattern}|{_PRINTF_RE.pattern}[A-Za-z0-9_])"
)


def _cpp_unescape(string: str) -> str:
    if "\\" not in string:
        return string
    return _CPP_ESCAPE_RE.sub(lambda m: _CPP_ESCAPES.get(m.group(), m.group()[1:]), string)


def _cpp_piece(match: re.Match[str]) -> tuple[str, str]:
    """Classify one lexer token: ``("text", value)`` for a complete string or raw literal,
    ``("skip", "")`` for a comment or an unterminated literal (they neither join nor split),
    ``("split", "")`` for anything else (a character literal ends a run of literals)."""
    if match.group("comment") is not None:
        return "skip", ""
    raw, string = match.group("raw", "string")
    if raw is not None:
        return ("text", raw) if match.group("rawend") else ("skip", "")
    if string is not None:
        return ("text", _cpp_unescape(string)) if match.group("stringend") else ("skip", "")
    return "split", ""


def _cpp_adjacent(content: str, end: int, start: int) -> bool:
    """Whether only whitespace (and line splices) separates two tokens."""
    gap = content[end:start].replace("\\\r\n", "").replace("\\\n", "")
    return not gap or gap.isspace()


def _cpp_literals(content: str) -> Iterator[tuple[str, int]]:
    """Yield adjacent C/C++ literals, retaining the line of the first token."""
    parts: list[str] = []
    start = end = 0
    for match in _CPP_TOKEN_RE.finditer(content):
        if parts and not _cpp_adjacent(content, end, match.start()):
            yield "".join(parts), start
            parts = []
        end = match.end()
        kind, text = _cpp_piece(match)
        if kind == "text":
            if not parts:
                start = match.start()
            parts.append(text)
        elif kind == "split" and parts:
            yield "".join(parts), start
            parts = []
    if parts:
        yield "".join(parts), start


def _skip_sql_gap(literal: str, pos: int) -> int:
    """First index from *pos* past quoting, whitespace and short SQL comments."""
    while pos < len(literal):
        if literal[pos] in '"`[]' or literal[pos].isspace():
            pos += 1
        elif literal.startswith("/*", pos):
            close = literal.find("*/", pos + 2, pos + 2 + _COMMENT_CAP)
            if close < 0:
                break
            pos = close + 2
        elif literal.startswith("--", pos):
            newline = literal.find("\n", pos, pos + 2 + _COMMENT_CAP)
            if newline < 0:
                break
            pos = newline + 1
        else:
            break
    return pos


def _is_dynamic(
    component: str, fragment: str, placeholders: list[re.Match[str]], qualifier: bool
) -> bool:
    """Whether a name component built around placeholders is runtime-chosen, not a static hint.

    Static only when stripping placeholders at its edges leaves a clean identifier that is not a
    schema (no qualification dot follows) and no placeholder sits inside it.
    """
    return (
        not fragment
        or fragment.startswith("_")
        or fragment.endswith("_")
        or qualifier
        or any(p.start() and p.end() < len(component) for p in placeholders)
    )


def _cpp_sql(literal: str) -> str:
    # Only a clean static table fragment at the boundary can be a table hint.
    def replace(match: re.Match[str]) -> str:
        component = match.group()
        placeholders = list(_PRINTF_RE.finditer(component))
        if not placeholders:
            return component
        fragment = _PRINTF_RE.sub("", component)
        next_char = _skip_sql_gap(literal, match.end())
        if _is_dynamic(
            component, fragment, placeholders, literal[next_char : next_char + 1] == "."
        ):
            return _DYNAMIC_TABLE
        return fragment

    return _CPP_COMPONENT_RE.sub(replace, literal)


# A literal must contain one of these verb shapes to be treated as SQL at all.
# ``UPDATE`` alone matches prose ("update the settings"), so it requires its
# ``SET`` companion; ``SELECT`` requires ``FROM``. ``INSERT OR`` takes SQLite's five
# conflict words only, as "insert or update into list" is prose.
_INSERT_INTO = r"\bINSERT\s+(?:(?:OR\s+(?:ROLLBACK|ABORT|FAIL|IGNORE|REPLACE)|IGNORE)\s+)?INTO\s"
_SQL_VERB_RE = re.compile(
    r"\bSELECT\s[\s\S]+?\sFROM\s"
    rf"|{_INSERT_INTO}"
    r"|\bUPDATE\s+\S+\s+SET\s"
    r"|\bDELETE\s+FROM\s"
    r"|\bMERGE\s+INTO\s",
    re.IGNORECASE,
)

# A literal that opens with a statement verb is judged by :func:`reads_as_sql`.
# For the other openers (``WITH``, ``CREATE``, ``MERGE``, a preamble) one of these
# must hold: real SQL in code is upper-cased or carries SQL punctuation, prose is neither.
_UPPER_VERB_RE = re.compile(r"\b(?:SELECT|INSERT|UPDATE|DELETE|MERGE)\b")
_SQL_PUNCT_RE = re.compile(r"[*=;()]")

# Verb-anchored table extraction for the regex fallback path. The token class
# excludes interpolation openers so ``FROM {table}`` captures nothing.
_TABLE_TOKEN = r'([A-Za-z_"\[`][\w."\[\]`$]*)'
_VERB_TABLE_RES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("select", re.compile(r"\bFROM\s+" + _TABLE_TOKEN, re.IGNORECASE)),
    ("join", re.compile(r"\bJOIN\s+" + _TABLE_TOKEN, re.IGNORECASE)),
    ("insert", re.compile(_INSERT_INTO + r"\s*" + _TABLE_TOKEN, re.IGNORECASE)),
    # ``ON DUPLICATE KEY UPDATE c = ...`` and ``DO UPDATE SET`` name no table.
    (
        "update",
        re.compile(
            r"\bKEY(?:\s|\\[nrt])+UPDATE\b|\bUPDATE\s+(?!SET\b)" + _TABLE_TOKEN, re.IGNORECASE
        ),
    ),
    ("delete", re.compile(r"\bDELETE\s+FROM\s+" + _TABLE_TOKEN, re.IGNORECASE)),
)
_WRITE_VERBS = frozenset({"insert", "update", "delete"})

# ``FETCH [direction] FROM <cursor>`` names a cursor, not a table, though the FROM
# capture above reads it as one (``DECLARE c CURSOR FOR ...`` then ``FETCH NEXT FROM
# c``). The capture is skipped where it starts at the FROM of such a clause and names
# a cursor the literal declares. A table that shares a cursor's name is still read
# where a query reads it. T-SQL's ``FROM GLOBAL <cursor>`` is read the same way. A
# ``@variable`` cursor never matches the table token. FETCH is reserved in T-SQL,
# MySQL and PostgreSQL, so no column carries the name unquoted; PostgreSQL's ``MOVE``
# is not reserved (``SELECT id, move FROM orders``) and is left out.
_CURSOR_NAME = r'(?P<name>"[^"]+"|`[^`]+`|\[[^\]]+\]|[A-Za-z_]\w*)'
_CURSOR_DECLARE_RE = re.compile(
    r"\bDECLARE\s+" + _CURSOR_NAME + r"(?:\s+(?:BINARY|ASENSITIVE|INSENSITIVE|NO|SCROLL))*"
    r"\s+CURSOR\b",
    re.IGNORECASE,
)
_CURSOR_FETCH_RE = re.compile(
    r"\bFETCH"
    r"(?:\s+(?:NEXT|PRIOR|FIRST|LAST|ABSOLUTE|RELATIVE|FORWARD|BACKWARD|ALL|[-+]?\d+|@\w+))*"
    r"\s+(?P<kw>FROM|IN)\s+(?:GLOBAL\s+)?" + _CURSOR_NAME + r"(?![\w.])",
    re.IGNORECASE,
)


def _cursor_fetches(literal: str) -> set[int]:
    """The offsets of the FROM in each ``FETCH ... FROM <cursor>`` of a cursor *literal* declares."""
    cursors = {strip_quotes(m["name"]).lower() for m in _CURSOR_DECLARE_RE.finditer(literal)}
    if not cursors:
        return set()
    return {
        m.start("kw")
        for m in _CURSOR_FETCH_RE.finditer(literal)
        if strip_quotes(m["name"]).lower() in cursors
    }


# Identifier-shaped tokens a naive FROM/JOIN capture can grab instead of a
# table name: SQL keywords (``FROM (SELECT``) and English stopwords from prose
# that slipped past the literal gate. Normalization already rejects
# non-identifiers; this rejects identifier-shaped non-tables.
_SQL_KEYWORDS = frozenset(
    {
        "select", "where", "set", "values", "on", "using", "lateral", "unnest", "dual",
        "the", "a", "an", "this", "that", "all", "each", "your", "their", "its",
    }
)  # fmt: skip

_MIN_LITERAL_LEN = 12

# A SQL literal *opens* with SQL. Prose that happens to satisfy the verb shape
# does not: a docstring reading "The incremental update path re-parses ... would
# SELECT the whole table ... vanished from a file" clears every gate above and
# yielded the tables ``path`` and ``would``. Anchoring to the start rejects
# prose as a class instead of blocklisting the English words it leaks.
#
# The opener set is deliberately wider than the statement verbs. A query is
# routinely preceded by a named-query comment (``-- name: get_user``, the
# aiosql/yesql/sqlc/HugSQL convention), a ``CREATE TABLE x AS SELECT ... FROM
# y`` whose read of ``y`` is a real consumer, an ``EXPLAIN``, or a T-SQL
# ``DECLARE``/``SET``/``BEGIN`` preamble. Requiring a bare statement verb threw
# all of those away; the verb gate below still decides whether it is SQL.
_SQL_COMMENT_PREFIX_RE = re.compile(r"^(?:\s|--[^\n]*\n|/\*.*?\*/)+", re.DOTALL)
_SQL_OPENER_RE = re.compile(
    r"^[(\s]*(?:"
    r"WITH|SELECT|INSERT|UPDATE|DELETE|MERGE|REPLACE|UPSERT"
    r"|CREATE|EXPLAIN|TRUNCATE|CALL|EXEC(?:UTE)?|DECLARE|SET|BEGIN|COPY"
    r")\b",
    re.IGNORECASE,
)


# ``WITH name [(columns)] AS (``: one named subquery of a WITH clause. The next one follows a
# comma. A name may be quoted the way a dialect quotes an identifier: ``"name"``, ```name```,
# ``[name]``.
_CTE_HEAD_RE = re.compile(
    r'\s*(?P<name>"[^"]+"|`[^`]+`|\[[^\]]+\]|[A-Za-z_]\w*)\s*(?:\([^()]*\))?\s*AS\s*'
    r"(?:NOT\s+MATERIALIZED\s*|MATERIALIZED\s*)?\(",
    re.IGNORECASE,
)
_WITH_RE = re.compile(r"\bWITH\s+(?:RECURSIVE\s+)?", re.IGNORECASE)


# A literal sqlglot's tokenizer cannot read: the quoted names and strings are taken whole, and the
# comments are what the scan meets outside them, from left to right. A block comment opens
# another inside it, as the tokenizer reads it, so ``_block_comment_end`` finds its end.
_UNREAD_SCAN_RE = re.compile(
    r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"|`[^`]*`|\[[^\]]*\]|(?P<comment>--[^\n]*|/\*)",
    re.DOTALL,
)
_BLOCK_COMMENT_MARK_RE = re.compile(r"/\*|\*/")
_NOT_SPACE_RE = re.compile(r"\S")


@functools.lru_cache(maxsize=1)
def _tokenizer() -> Tokenizer | None:
    """sqlglot's tokenizer with the three ways a name is quoted: ``"a"``, ```a``` and ``[a]``. None
    where sqlglot is not installed."""
    try:
        from sqlglot import Tokenizer
    except ImportError:
        return None

    class Quoted(Tokenizer):
        IDENTIFIERS: ClassVar[list[str | tuple[str, str]]] = ['"', "`", ("[", "]")]

    return Quoted()


def _block_comment_end(literal: str, start: int) -> int:
    """The offset after the block comment that opens at *start*, or the end of *literal*.

    A ``/*`` inside the comment opens one that its own ``*/`` closes, as sqlglot's tokenizer
    reads it.
    """
    depth = 0
    for mark in _BLOCK_COMMENT_MARK_RE.finditer(literal, start):
        depth += 1 if mark.group(0) == "/*" else -1
        if depth == 0:
            return mark.end()
    return len(literal)


def _blank_comments_unread(literal: str) -> str:
    """*literal* with its comments blanked, for a literal the tokenizer cannot read."""
    out: list[str] = []
    pos = 0
    while (m := _UNREAD_SCAN_RE.search(literal, pos)) is not None:
        if m.group("comment") is None:
            out.append(literal[pos : m.end()])
            pos = m.end()
            continue
        end = _block_comment_end(literal, m.start()) if m.group(0) == "/*" else m.end()
        out.append(literal[pos : m.start()])
        out.append(_NOT_SPACE_RE.sub(" ", literal[m.start() : end]))
        pos = end
    out.append(literal[pos:])
    return "".join(out)


def _without_comments(literal: str) -> str:
    """*literal* with its ``--`` and ``/* */`` comments blanked, offsets and line breaks kept.

    A comment between two named subqueries then does not end the WITH clause. The comments are
    those sqlglot's tokenizer skips: the text between two tokens that is not white space. A
    literal the tokenizer cannot read has its comments read by a left to right scan that takes
    each quoted name or string whole.
    """
    tokenizer = _tokenizer()
    if tokenizer is None:
        return literal
    try:
        from sqlglot.errors import TokenError

        tokens = tokenizer.tokenize(literal)
    except TokenError:
        return _blank_comments_unread(literal)
    out: list[str] = []
    end = -1  # the offset of the last character of the previous token
    for token in tokens:
        out.append(_NOT_SPACE_RE.sub(" ", literal[end + 1 : token.start]))
        out.append(literal[token.start : token.end + 1])
        end = token.end
    out.append(_NOT_SPACE_RE.sub(" ", literal[end + 1 :]))
    return "".join(out)


class _CteScope(NamedTuple):
    """One WITH clause of a literal: where it serves and the named subqueries it holds."""

    start: int  # the offset of WITH
    end: int  # the offset where the query that WITH serves ends
    recursive: bool
    names: list[str]  # lower-cased and unquoted, in the order written
    bodies: list[tuple[int, int]]  # the offsets of the ( and ) of each body


_OPEN_PAREN_RE = re.compile(r"\(")


def _scope_end(literal: str, at: int, statement_ends: list[int]) -> int:
    """The offset where the query written at *at* ends: its statement or its parenthesis."""
    end = statement_ends[bisect.bisect_left(statement_ends, at)]
    for opener in _OPEN_PAREN_RE.finditer(literal, 0, at):
        close = match_paren(literal, opener.start(), len(literal))
        if at < close < end:
            end = close
    return end


def _cte_scopes(literal: str) -> list[_CteScope]:
    """The WITH clauses of *literal*, each with its names, their bodies and where it serves.

    A name is bound with ``WITH name [(columns)] AS (``; the next one follows a comma. Comments
    are read out first. A name is no table, though ``FROM name`` reads it. Limit: a ``(`` inside a
    string literal before a WITH can move the end of its scope outward, which only makes the scope
    too large.
    """
    literal = _without_comments(literal)
    statement_ends: list[int] = []
    offset = 0
    for statement in split_top_level(literal, ";"):
        offset += len(statement)
        statement_ends.append(offset)
        offset += 1
    scopes: list[_CteScope] = []
    for start in _WITH_RE.finditer(literal):
        at = start.end()
        names: list[str] = []
        bodies: list[tuple[int, int]] = []
        while head := _CTE_HEAD_RE.match(literal, at):
            names.append(strip_quotes(head.group("name")).lower())
            close = match_paren(literal, head.end() - 1, len(literal))
            bodies.append((head.end() - 1, close if close >= 0 else len(literal)))
            after = literal[close + 1 :].lstrip() if close >= 0 else ""
            if close < 0 or not after.startswith(","):
                break
            at = literal.index(",", close) + 1
        if names:
            end = _scope_end(literal, start.start(), statement_ends)
            recursive = "recursive" in start.group(0).lower()
            scopes.append(_CteScope(start.start(), end, recursive, names, bodies))
    return scopes


def _names_bound_at(scopes: list[_CteScope], at: int) -> set[str]:
    """The names that a table reference written at offset *at* sees.

    For each WITH around the reference: every name of it where the reference is in the query it
    serves; the names before the CTE whose body holds the reference (all of them under WITH
    RECURSIVE) where it is in a body.
    """
    bound: set[str] = set()
    for scope in scopes:
        if not scope.start <= at < scope.end:
            continue
        inside = next((i for i, (a, b) in enumerate(scope.bodies) if a < at < b), None)
        if inside is None or scope.recursive:
            bound.update(scope.names)
        else:
            bound.update(scope.names[:inside])
    return bound


def _bound_names(table: object, exp: object) -> set[str]:
    """The lower-cased CTE names that a reference *table* sees.

    For each WITH around the reference: every name of it where the reference is in the query it
    serves; the names before the CTE whose body holds the reference (all of them under WITH
    RECURSIVE) where it is in a body. *exp* is ``sqlglot.exp``.

    ``sqlglot.optimizer.scope`` gives other answers: it matches a name as written, not lower-cased,
    puts the target of a write in no scope, and under WITH RECURSIVE binds no later name, which
    PostgreSQL allows, and the CTE's own name only where its body is a UNION.
    """
    bound: set[str] = set()
    node = table
    while (parent := node.parent) is not None:
        if isinstance(parent, exp.CTE) and isinstance(parent.parent, exp.With):
            with_ = parent.parent
            names = [c.alias.lower() for c in with_.expressions]
            at = with_.expressions.index(parent)
            bound.update(names if with_.args.get("recursive") else names[:at])
        elif (with_ := parent.args.get("with")) is not None and node is not with_:
            bound.update(c.alias.lower() for c in with_.expressions)
        node = parent
    return bound


def _opens_with_sql(literal: str) -> bool:
    """True when *literal* begins with SQL, ignoring any leading comment."""
    stripped = _SQL_COMMENT_PREFIX_RE.sub("", literal, count=1)
    return bool(_SQL_OPENER_RE.match(stripped))


def _written_tables(stmt: Any, exp: Any) -> dict[int, str | None]:
    """``{id(table node): verb}`` of the tables *stmt* writes.

    Every other table it names is only read: the source of an ``INSERT .. SELECT``,
    of an ``UPDATE .. FROM`` or of a ``MERGE``, and a table in a subquery. A write may
    sit inside a ``WITH``, so each one in the tree counts. ``UPDATE o SET .. FROM orders o``
    writes ``orders``: its target is an alias, and has None here for no table at all.
    """
    written: dict[int, str | None] = {}
    for node in stmt.find_all(exp.Insert, exp.Update, exp.Delete, exp.Merge, exp.Create):
        verb = type(node).__name__.lower()
        if verb == "create":
            # CREATE TABLE x AS SELECT fills x. A view holds no rows of its own.
            if node.kind != "TABLE" or node.expression is None:
                continue
            verb = "insert"
        for table in _write_targets(node, verb, exp):
            source = _aliased(node, table, exp) if verb in ("update", "delete") else None
            written[id(table)] = None if source is not None else verb
            if source is not None:
                written[id(source)] = verb
    return written


def _write_targets(write: Any, verb: str, exp: Any) -> list[Any]:
    """The table nodes *write* names as its targets."""
    # INSERT INTO t (a, b) wraps the table in its column list.
    targets = [write.this.this if isinstance(write.this, exp.Schema) else write.this]
    if verb == "delete":
        # DELETE t1, t2 FROM ... names its targets apart from the FROM table.
        targets = write.args.get("tables") or targets
    elif verb == "update":
        targets = _set_tables(write, exp) or targets
    return [t for t in targets if isinstance(t, exp.Table)]


def _set_tables(update: Any, exp: Any) -> list[Any]:
    """The tables whose columns *update* sets by a qualified name (``SET b.paid = 1``)."""
    owners = {
        item.this.table.lower()
        for item in update.expressions
        if isinstance(item, exp.EQ) and isinstance(item.this, exp.Column) and item.this.table
    }
    return [
        t
        for t in update.find_all(exp.Table)
        if t.alias_or_name.lower() in owners and t.find_ancestor(exp.Select, exp.Update) is update
    ]


def _aliased(write: Any, target: Any, exp: Any) -> Any:
    """The table that *write* itself, or its ``WITH``, gives *target*'s name; None without one."""
    name = target.name.lower()
    if target.db:
        return None
    for table in write.find_all(exp.Table):
        if (
            table.alias.lower() == name
            and table.name.lower() != name
            and table.find_ancestor(exp.Select, type(write)) is write
        ):
            return table
    # T-SQL writes through a CTE to the table under it.
    bound = (cte for cte in write.find_all(exp.CTE) if cte.alias.lower() == name)
    return next((cte.find(exp.Table) for cte in bound), None)


def _is_cut(literal: str, end: int) -> bool:
    """Whether the name ending at *end* runs into an interpolation (``level${n}``)."""
    return literal.startswith(("{", "%", "#{"), end) or literal.startswith("${", end - 1)


_JVM_EXTENSIONS = JAVA | KOTLIN

_JPQL_QUERY_RE = re.compile(r"(?<![A-Za-z0-9_])(?:@|\.)?Query\b")
_JPQL_NAMED_QUERY_RE = re.compile(r"@(NamedNativeQuery|NamedQuery)\b")
_JPQL_NATIVE_FLAG_RE = re.compile(r"\bnativeQuery\s*=\s*true\b")
_CREATE_QUERY_RE = re.compile(r"(?<![A-Za-z0-9_])createQuery\s*\($")


def _is_enclosing_open(content: str, opener_pos: int, target_pos: int) -> bool:
    """True when *target_pos* lies inside the parentheses opened at *opener_pos*."""
    paren_idx = content.find("(", opener_pos, target_pos)
    if paren_idx == -1:
        return False
    depth = 0
    in_str = False
    quote = ""
    i = paren_idx
    while i < target_pos:
        ch = content[i]
        if in_str:
            if ch == "\\" and i + 1 < target_pos:
                i += 2
                continue
            if content.startswith(quote, i):
                in_str = False
                i += len(quote)
                continue
        else:
            if content.startswith(('"""', "'''"), i):
                in_str = True
                quote = content[i : i + 3]
                i += 3
                continue
            if ch in ('"', "'", "`"):
                in_str = True
                quote = ch
            elif ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    return False
        i += 1
    return depth > 0


def _find_enclosing_block(content: str, opener_pos: int) -> str | None:
    """The span from *opener_pos* to matching ``)``, or None if unparenthesized."""
    paren_idx = content.find("(", opener_pos)
    if paren_idx == -1:
        return None
    depth = 0
    in_str = False
    quote = ""
    i = paren_idx
    n = len(content)
    while i < n:
        ch = content[i]
        if in_str:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if content.startswith(quote, i):
                in_str = False
                i += len(quote)
                continue
        else:
            if content.startswith(('"""', "'''"), i):
                in_str = True
                quote = content[i : i + 3]
                i += 3
                continue
            if ch in ('"', "'", "`"):
                in_str = True
                quote = ch
            elif ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    return content[opener_pos : i + 1]
        i += 1
    return content[opener_pos:]


def _is_jpql(
    content: str,
    start: int,
    named_positions: list[int] | None = None,
    query_positions: list[int] | None = None,
) -> bool:
    """True when string literal at *start* is a Java/Kotlin JPQL query."""
    window = content[max(0, start - 200) : start]
    prefix = re.sub(r"(?:\s|//[^\n]*\n|/\*.*?\*/)+$", "", window)
    if _CREATE_QUERY_RE.search(prefix):
        return True

    if named_positions is None:
        named_positions = [
            m.start()
            for m in _JPQL_NAMED_QUERY_RE.finditer(content[:start])
            if m.group(1) == "NamedQuery"
        ]
    idx = bisect.bisect_right(named_positions, start) - 1
    if idx >= 0:
        pos = named_positions[idx]
        if _is_enclosing_open(content, pos, start):
            return True

    if query_positions is None:
        query_positions = [m.start() for m in _JPQL_QUERY_RE.finditer(content[:start])]
    idx = bisect.bisect_right(query_positions, start) - 1
    if idx >= 0:
        pos = query_positions[idx]
        if _is_enclosing_open(content, pos, start):
            block = _find_enclosing_block(content, pos)
            if block is not None and not _JPQL_NATIVE_FLAG_RE.search(block):
                return True

    return False


# What joins two literals into one string: ``+``, PHP's ``.``, a Ruby line
# continuation, and nothing at all in Python.
_LITERAL_JOIN_RE = re.compile(r"\s*[+.\\]?\s*")


def _joined_literals(content: str) -> Iterator[tuple[str, int]]:
    """``(text, offset)`` of each string literal, those written as one string joined."""
    text, start, end = "", 0, -1
    for m in _STRING_RE.finditer(content):
        literal = next(g for g in m.groups() if g is not None)
        if end >= 0 and _LITERAL_JOIN_RE.fullmatch(content, end, m.start()):
            text += literal
        else:
            if end >= 0:
                yield text, start
            text, start = literal, m.start()
        end = m.end()
    if end >= 0:
        yield text, start


_CPP_REPLACE_INTO_RE = re.compile(r"^(\s*)REPLACE(?=\s+INTO\b)")


def _jpql_positions(content: str) -> tuple[list[int], list[int]]:
    """Offsets of ``@NamedQuery`` annotations and query-building calls, for :func:`_is_jpql`."""
    named = [
        m.start() for m in _JPQL_NAMED_QUERY_RE.finditer(content) if m.group(1) == "NamedQuery"
    ]
    return named, [m.start() for m in _JPQL_QUERY_RE.finditer(content)]


def _candidate_literals(content: str, suffix: str) -> Iterator[tuple[str, int]]:
    """``(text, offset)`` of each string literal, adjacent ones joined. C/C++ reads MySQL ``REPLACE INTO`` as ``INSERT INTO``."""
    if suffix in RUST:
        return rust_literals(content)
    if suffix in CPP:
        return (
            (_CPP_REPLACE_INTO_RE.sub(r"\1INSERT", s, count=1) if "REPLACE" in s else s, start)
            for s, start in _cpp_literals(content)
        )
    return _joined_literals(content)


def _looks_like_sql(s: str, cpp: bool) -> bool:
    """Whether literal *s* reads as a SQL statement (C/C++ also accepts a printf-built name)."""
    if len(s) < _MIN_LITERAL_LEN or not _opens_with_sql(s) or not _SQL_VERB_RE.search(s):
        return False
    if opens_statement(s):
        return reads_as_sql(s) or bool(cpp and _CPP_ATTACHED_PRINTF_RE.search(s))
    return bool(
        _UPPER_VERB_RE.search(s)
        or _SQL_PUNCT_RE.search(s)
        or (cpp and _CPP_ATTACHED_PRINTF_RE.search(s))
    )


#: Languages whose strings interpolate a bare ``$name``.
_DOLLAR_NAMES = KOTLIN | PHP
#: ``level$n``. A ``$`` that no name follows is a plain character there too.
_DOLLAR_NAME_RE = re.compile(r"\$[^\W\d]")


class SqlStringsDialect:
    """Consumers from SQL literals in app code (all supported app languages)."""

    name = "sql-strings"
    extensions = PYTHON | JS_TS | JAVA | KOTLIN | GO | CSHARP | RUBY | PHP | CPP | RUST
    # A SQL literal holds one of the verbs `_SQL_VERB_RE` reads, in some case.
    requires = tuple(
        spelling
        for verb in ("select", "insert", "update", "delete", "merge")
        for spelling in (verb.upper(), verb, verb.capitalize())
    )

    @classmethod
    def file_gate(cls, ctx: ScanContext) -> bool:
        """C/C++ reads split verbs; other languages retain their original gate."""
        return _cpp_might_have_sql(ctx.content) if ctx.suffix in CPP else ctx.has_any(cls.requires)

    def extract(self, ctx: ScanContext) -> list[Contract]:
        found = [
            (table_raw, verb, line)
            for literal, lines in self._sql_literals(ctx)
            for table_raw, verb in self._tables_in(literal)
            for line in lines
            if not (
                table_raw.lower().strip('"`[]') in _SQL_KEYWORDS
                or (ctx.suffix in CPP and _DYNAMIC_TABLE in table_raw.lower())
                or (ctx.suffix in _DOLLAR_NAMES and _DOLLAR_NAME_RE.search(table_raw))
            )
        ]
        found.sort(key=lambda use: use[2])  # a constant is read below the line it is written on
        return dedup_consumers(
            ctx, self.name, found, origin=ContractOrigin.SQL_STRING, per_verb=False
        )

    @classmethod
    def _sql_literals(cls, ctx: ScanContext) -> list[tuple[str, list[int]]]:
        """``(literal, lines that use it)`` for each SQL-looking literal outside a comment."""
        content, suffix = ctx.content, ctx.suffix
        cpp = suffix in CPP
        jpql = _jpql_positions(content) if suffix in _JVM_EXTENSIONS else None
        rust: RustUses | None = None
        literals: list[tuple[str, list[int]]] = []
        for s, start in _candidate_literals(content, suffix):
            if not _looks_like_sql(s, cpp):
                continue
            if suffix in RUST:
                rust = rust or RustUses(content)
                literals.append((s, rust.lines(start)))
                continue
            if ctx.in_comment(start):
                continue
            if cpp:
                s = _cpp_sql(s)
            if jpql is not None and _is_jpql(content, start, *jpql):
                continue
            literals.append((s, [line_at(content, start)]))
        return literals

    def _tables_in(self, literal: str) -> list[tuple[str, str]]:
        """``(raw_table, verb)`` pairs, AST-first with regex fallback.

        Written tables come first: the caller keeps the first verb of a table.
        """
        found = self._parse_tables(literal)
        if found is None:
            found = self._match_tables(literal)
        return sorted(found, key=lambda pair: pair[1] not in _WRITE_VERBS)

    @staticmethod
    def _match_tables(literal: str) -> list[tuple[str, str]]:
        """Table names by pattern, for a literal that does not parse."""
        found: list[tuple[str, str]] = []
        scopes = _cte_scopes(literal)
        cursor_fetches = _cursor_fetches(literal)
        for verb, pattern in _VERB_TABLE_RES:
            for m in pattern.finditer(literal):
                if m.start() in cursor_fetches:
                    continue
                name = m.group(1)
                if name is None or _is_cut(literal, m.end(1)):
                    continue
                schema, table = split_qualified(name)
                # The target of a write is a table, though a WITH binds its name. Only an
                # unqualified name is bound, as on the parsed path.
                if (
                    verb in _WRITE_VERBS
                    or schema is not None
                    or table.lower() not in _names_bound_at(scopes, m.start(1))
                ):
                    found.append((name, verb))
        return found

    @staticmethod
    def _parse_tables(literal: str) -> list[tuple[str, str]] | None:
        """Table names via sqlglot, or ``None`` when the literal won't parse."""
        try:
            import sqlglot
            from sqlglot import exp
        except ImportError:
            return None
        from repowise.core.ingestion.sql_parse import parse_sql

        try:
            statements = parse_sql(
                literal, error_level=sqlglot.ErrorLevel.RAISE, psql_meta_commands=False
            )
        except Exception:
            return None
        found: list[tuple[str, str]] = []
        for stmt in statements:
            if stmt is None:
                return None
            written = _written_tables(stmt, exp)
            # A CTE alias is a name bound by this statement, not a table it
            # reads. sqlglot models a reference to one as exp.Table all the
            # same, so ``WITH ranked AS (...) ... FROM ranked`` reported a
            # table named ``ranked``. Only unqualified references shadow, and
            # only those that come after the binding: inside the body of a
            # CTE, the names of the CTEs before it are bound, and its own (and
            # the later ones) only under WITH RECURSIVE.
            for table in stmt.find_all(exp.Table):
                name = table.name
                verb = written.get(id(table), "select")
                if not name or verb is None:
                    continue
                if not table.db and name.lower() in _bound_names(table, exp):
                    continue
                raw = f"{table.db}.{name}" if table.db else name
                found.append((raw, verb))
        return found if found else None
