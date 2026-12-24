"""Whether a string in the code is a SQL statement or a sentence that opens like one.

``UPDATE``, ``DELETE``, ``SELECT`` and ``INSERT`` are English verbs, so an API
description ("Update an existing API"), a button ("Select an item from the
menu") or a log line opens the way a statement does. :func:`reads_as_sql` asks
for what the grammar puts after the verb: ``UPDATE t`` its ``SET c =``, a table
a clause or the end, a select list items a sentence does not form. The words it
knows are SQL's own; no list of English words decides.

A text cut short is still a statement: code glues SQL from several strings, so
the end of the text, and a value only known at run time, stand for any clause.
A verb in title case ("Delete from cart") is how a label is written and hardly
ever how SQL is, so there the text must also show a mark of SQL.

Ceilings: a sentence with SQL's exact form ("select item from menu") reads as SQL, and
``select id from users u``, with an alias it never uses and no clause, as a sentence.
"""

from __future__ import annotations

import re

#: ``${x}``, ``{x}``, ``#{x}`` and ``{{ x }}``, read as this package's hole.
_TEMPLATE_RE = re.compile(r"[$#]?\{\{?[^{}]*\}\}?")
#: A value the code puts into the text: a hole, ``%s``, ``%[1]s``, ``$1``, ``$name``,
#: ``:name``, ``@name``, ``?``.
_VALUE = r"(?:repowise_hole\b|%\(?\w+\)?s?|%\[\d+\]\w|[$:@]\w+|\?)"
#: A name: quoted (also with an escape, ``\"t\"`` or ``""t""``), or bare characters
#: with any placeholder in them (``%s_log``). ``users:`` is a word before a colon.
_WORD = (
    r'(?:""[^"]+""|\\"[^"\\]+\\"|"[^"]+"|`[^`]+`|\[[^\]]+\]'
    r'|(?:%\[\d+\]\w|:(?=\w)|[^\s(),;:."`\[\]])+)'
)
_TABLE = rf"(?:{_WORD}(?:\.\.?{_WORD})*)"
_COMMENTS_RE = re.compile(r"(?:--|#\s)[^\n]*(?:\n|$)|/\*.*?(?:\*/|\Z)", re.DOTALL)
_VERB_RE = re.compile(r"[\s(]*(SELECT|INSERT|UPDATE|DELETE)\b\s*", re.IGNORECASE)

#: What may follow a table in a FROM list. A keyword English uses too (``for``,
#: ``with``, ``order``) counts only with the word SQL puts after it.
_CLAUSE = (
    r"(?:[;)]|\Z|" + _VALUE + r"|WHERE\b|PREWHERE\b|HAVING\b|LIMIT\b|OFFSET\b|FETCH\s+(?:FIRST|NEXT)\b"
    r"|UNION\b|INTERSECT\b|EXCEPT\b|MINUS\b|RETURNING\b|OUTPUT\b|FINAL\b|QUALIFY\b|WINDOW\s"
    r"|(?:GROUP|ORDER(?:\s+SIBLINGS)?|CLUSTER|DISTRIBUTE|SORT|CONNECT|PARTITION)\s+BY\b|PARTITION\s*\("
    r"|(?:(?:NATURAL|INNER|LEFT|RIGHT|FULL|CROSS|OUTER|SEMI|ANTI|ANY|ALL|ASOF|GLOBAL)\s+)*(?:JOIN|APPLY)\b"
    r"|STRAIGHT_JOIN\b|LATERAL\b|ARRAY\s+JOIN\b|USING\s+" + _TABLE + r"|WITH\s*\(|\(?NOLOCK\)?"
    r"|FOR\s+(?:UPDATE|SHARE|KEY|NO\s+KEY|SYSTEM_TIME|JSON|XML|BROWSE)\b"
    r"|(?:USE|FORCE|IGNORE)\s+(?:INDEX|KEY)\b|INDEXED\s+BY\b|START\s+WITH\b|OPTION\s*\("
    r"|(?:TABLE)?SAMPLE\b|(?:UN)?PIVOT\b|SETTINGS\b|FORMAT\s+\w+\s*;?\s*\Z|LOCK\s+IN\b|INTO\s|ALLOW\s+FILTERING\b"
    r"|AS\s+OF\b|ON\s+CLUSTER\b|EMIT\s+CHANGES\b)"
)  # fmt: skip
_CLAUSE_RE = re.compile(_CLAUSE, re.IGNORECASE)
_FROM_RE = re.compile(r"\bFROM\b\s*", re.IGNORECASE)
_SOURCE_RE = re.compile(
    rf"(?:ONLY\s+)?({_TABLE})(\()?\s*(?:(?!{_CLAUSE})(AS\s+)?(?!{_CLAUSE})({_WORD}))?\s*",
    re.IGNORECASE,
)
_COMMA_RE = re.compile(r",\s*")
_WHERE_RE = re.compile(r"\bWHERE\b\s*", re.IGNORECASE)
#: A ``WHERE`` that compares nothing: cut there, or a boolean column or call.
_FLAG_RE = re.compile(rf"\Z|(?:NOT\s+)?{_TABLE}\s*(?:\(|(?:AND|OR)\b|{_CLAUSE})", re.IGNORECASE)
_COMPARISON_RE = re.compile(
    rf"[=<>!~]|{_VALUE}|\b(?:LIKE|ILIKE|BETWEEN|EXISTS|MATCH|REGEXP|RLIKE|GLOB|SIMILAR)\b"
    r"|\bIN\s*(?:\(|\Z)|\bIS\s+(?:NOT\s+)?(?:NULL|TRUE|FALSE|DISTINCT)\b",
    re.IGNORECASE,
)
_SET_RE = re.compile(
    rf"\bSET\b\s*(?:\Z|{_VALUE}|\(|{_TABLE}\s*(?:\[[^\]]*\]\s*)?(?:[-+*/|&^%]?=|{_VALUE}))",
    re.IGNORECASE,
)
#: What an ``UPDATE`` holds before its ``SET``: tables, or a join or a hint on one.
_UPDATED_RE = re.compile(
    rf"(?:(?:ONLY|LOW_PRIORITY|IGNORE|OR\s+\w+|TOP\s*\([^)]*\))\s+)*{_TABLE}(?:\s+(?:AS\s+)?{_WORD})?\s*"
    rf"(?:,\s*{_TABLE}(?:\s+(?:AS\s+)?{_WORD})?\s*)*(?:\Z|\bWITH\s*\(|PARTITION\s*\("
    r"|(?:USE|FORCE|IGNORE)\s+(?:INDEX|KEY)\b|(?:\w+\s+)*JOIN\b)",
    re.IGNORECASE,
)
_INTO_RE = re.compile(
    rf"(?:(?:LOW_PRIORITY|DELAYED|HIGH_PRIORITY|IGNORE|OR\s+\w+)\s+)*(?:INTO|OVERWRITE)\s+(?:TABLE\s+)?"
    rf"{_TABLE}\s*(?:AS\s+\w+\s*)?(?P<then>\(|\Z|{_VALUE}|;|(?:VALUES?|SELECT|DEFAULT\s+VALUES|SET|WITH|OUTPUT"
    r"|OVERRIDING|EXEC(?:UTE)?|PARTITION|FORMAT|SETTINGS|ON\s+(?:CONFLICT|DUPLICATE))\b)",
    re.IGNORECASE,
)  # fmt: skip
_ROWS_RE = re.compile(rf"VALUES?\b|SELECT\b|WITH\b|DEFAULT\b|OUTPUT\b|{_VALUE}", re.IGNORECASE)
#: A select item no statement writes: bare words in a row, with no ``AS``, whatever
#: follows ("a file (*.csv)", "the operating system / protocol").
_SENTENCE_RE = re.compile(r"[A-Za-z][A-Za-z']*\s+[A-Za-z][A-Za-z']*(?:\s+[A-Za-z(][\s\S]*)?")
_ITEM_WORDS_RE = re.compile(
    r"\b(?:AS|CASE|NOT|IS|NULL|OVER|INTERVAL|INTO|DIV|MOD|COLLATE|LIKE|BETWEEN|AT\s+TIME)\b",
    re.IGNORECASE,
)
#: A select item that is no English: ``*``, ``u.name``, ``count(*)``.
_COLUMN_RE = re.compile(r"\*|\w+\.(?:\w+|\*)|\w+\s*\(\s*\*\s*\)[^,]*")
#: What only a statement goes on with, after ``FROM t``: English has "where", "join" and
#: "for update" too, so each counts only with what SQL puts after it.
_COMPARES_RE = re.compile(
    rf"[=<>]|\bI?LIKE\s+(?:'|{_VALUE})|\b(?:IN|EXISTS)\s*\(|\bIS\s+(?:NOT\s+)?NULL\b"
    rf"|\bBETWEEN\s+(?:\d|'|{_VALUE})",
    re.IGNORECASE,
)
_GOES_ON_RE = re.compile(
    r"\b(?:ORDER|GROUP)\s+BY\b|\bJOIN\s+[\w.]+(?:\s+\w+)?\s+(?:ON\s+\w+\.|USING\s*\()"
    r"|\bFOR\s+UPDATE(?=\s*(?:[;)]|\Z|(?:NOWAIT|SKIP|OF)\b))|\bLIMIT\s+[\d:?$%]",
    re.IGNORECASE,
)
_DELETE_WORDS_RE = re.compile(r"(?:TOP|LOW_PRIORITY|QUICK|IGNORE)\b", re.IGNORECASE)
_QUANTIFIER_RE = re.compile(
    r"\s*(?:(?:DISTINCT|ALL|TOP\b\s*(?:\(\s*)?[^\s()]+(?:\s*\))?|SQL_\w+|STRAIGHT_JOIN)\s+)+",
    re.IGNORECASE,
)


def opens_statement(text: str) -> bool:
    """Whether *text* opens with one of the verbs :func:`reads_as_sql` judges."""
    return _VERB_RE.match(_COMMENTS_RE.sub(" ", text)) is not None


def reads_as_sql(text: str) -> bool:
    """Whether *text*, which opens with a statement verb, has that statement's form."""
    text = _TEMPLATE_RE.sub("repowise_hole", _COMMENTS_RE.sub(" ", text))
    verb = _VERB_RE.match(text)
    if verb is None:
        return False
    word, rest = verb.group(1), text[verb.end() :]
    label = not (word.isupper() or word.islower())
    return _FORMS[word.upper()](rest, word.isupper(), label)


def _update(rest: str, loud: bool, label: bool) -> bool:
    assigns = _SET_RE.search(rest)
    if assigns is not None:
        if _UPDATED_RE.match(rest[: assigns.start()]) is None:
            return False
        return not label or "=" in assigns.group()
    # Its SET may be in a run-time value; a sentence is hardly ever in upper case.
    return loud and re.match(rf"{_TABLE}\s*{_VALUE}", rest) is not None


def _insert(rest: str, loud: bool, label: bool) -> bool:
    into = _INTO_RE.match(rest)
    if into is None:
        return False
    if into.group("then") != "(":
        return not label or into.group("then") not in ("", ";")
    after = rest[into.end() :].partition(")")[2].strip()
    return not label or _ROWS_RE.match(after) is not None


def _delete(rest: str, loud: bool, label: bool) -> bool:
    source = _FROM_RE.search(rest)
    if source is None:
        return False
    before = rest[: source.start()].strip()
    if before and not loud and not _DELETE_WORDS_RE.match(before):
        # ``DELETE u FROM users u`` names a table it goes on to use; "delete rows from" does not.
        first = re.split(r"[\s,.]", before)[0]
        if not re.search(rf"\b{re.escape(first)}\b", rest[source.end() :], re.IGNORECASE):
            return False
    return _source(rest, source, loud and _shouts(source), label)


def _select(rest: str, loud: bool, label: bool) -> bool:
    source = _own_from(rest)
    if source is None:
        return not label  # a call (``SELECT now()``), or a text cut before its FROM
    items = rest[: source.start()]
    listed = _items(items)
    if not loud and any(_is_sentence(item) for item in listed):
        # ``id uid`` is a column and its name when the statement goes on as SQL does.
        where = _WHERE_RE.search(rest, source.end())
        compares = where is not None and _COMPARES_RE.search(rest, where.end())
        if not compares and not _GOES_ON_RE.search(rest, source.end()):
            return False
    # A sentence has no ``*`` and no ``u.name``, so its FROM may be cut short anywhere.
    marked = any(_COLUMN_RE.fullmatch(item) for item in listed)
    return _source(
        rest,
        source,
        loud and _shouts(source),
        label and not re.search(r"[*,.=]|\w\(", items),
        marked,
    )


def _shouts(source: re.Match[str]) -> bool:
    return source.group().strip().isupper()


def _last_table(after: str) -> tuple[re.Match[str] | None, str]:
    """The last table of the list *after* opens with, and the text behind it.

    The list stops at a function's rows. None where it, or the item after a comma, is no
    table. A text cut after a comma gives the table before it and ``","``."""
    at = 0
    while (table := _SOURCE_RE.match(after, at)) is not None:
        at = table.end()
        comma = _COMMA_RE.match(after, at)
        if table.group(2) or comma is None:
            return table, after[at:]
        at = comma.end()
        if at == len(after):
            return table, ","
    return None, after


def _source(
    whole: str, source: re.Match[str], loud: bool, label: bool, marked: bool = False
) -> bool:
    """Whether what follows the ``FROM`` at *source* is a table list and then a clause.

    *loud*: the keywords are upper case. *label*: nothing before is a mark of SQL, so a
    clause must be one. *marked*: what comes before is certainly SQL."""
    after = whole[source.end() :]
    if after.startswith("(") or not after.strip():
        return not label
    table, after = _last_table(after)
    if table is None:
        return False
    if table.group(2) or after == ",":
        return not label  # a function's rows, or the next table is in the next string
    clause = _CLAUSE_RE.match(after)
    if clause is None:
        return False
    if where := _WHERE_RE.search(after):
        condition = after[where.end() :]
        return bool(_FLAG_RE.match(condition) or _COMPARISON_RE.search(condition))
    if clause.group() not in ("", ";", ")"):
        return True
    return _may_end_at(whole, table, loud, label, marked)


def _may_end_at(whole: str, table: re.Match[str], loud: bool, label: bool, marked: bool) -> bool:
    """Whether a statement may end at *table*, for the flags of :func:`_source`."""
    name = table.group(4)
    if name and not table.group(3) and not _uses_alias(whole, name):
        return marked or (loud and _cut_before_where(whole, table))
    return not label


def _cut_before_where(whole: str, table: re.Match[str]) -> bool:
    """Whether the word behind *table*, an alias nothing uses, is one in SQL of upper case.

    "FROM THE LIST" is a table and a second word too, but in ``FROM users u`` the WHERE is
    in the next string. A sentence may be all upper case; it does not end in a space."""
    shouted = len(table.group(4)) > 2 and (table.group(1) + table.group(4)).isupper()
    return not shouted or whole[-1].isspace()


def _uses_alias(text: str, name: str) -> bool:
    """Whether *name* is read elsewhere: ``u.id``, ``COUNT(u)``, or ``u`` as a select item."""
    at = re.escape(name)
    return (
        re.search(rf"\b{at}\s*\.|(?:\A|[(,])\s*{at}\s*(?:[),]|\bFROM\b)", text, re.IGNORECASE)
        is not None
    )


def _is_sentence(item: str) -> bool:
    return bool(_SENTENCE_RE.fullmatch(item)) and _ITEM_WORDS_RE.search(item) is None


def _items(items: str) -> list[str]:
    quantifier = _QUANTIFIER_RE.match(items)
    return [i.strip() for i in items[quantifier.end() if quantifier else 0 :].split(",")]


def _own_from(text: str) -> re.Match[str] | None:
    """The ``FROM`` outside every parenthesis."""
    depth = at = 0
    for match in _FROM_RE.finditer(text):
        depth += text.count("(", at, match.start()) - text.count(")", at, match.start())
        at = match.start()
        if depth == 0:
            return match
    return None


_FORMS = {"UPDATE": _update, "INSERT": _insert, "DELETE": _delete, "SELECT": _select}
