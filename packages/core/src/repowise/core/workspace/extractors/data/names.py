"""Table-name normalization shared by every data dialect.

All the false links in table matching come from name mismatches: quoting
(``"users"`` / `` `users` `` / ``[users]``), schema prefixes
(``public.users`` vs ``users``), and case (``Users`` vs ``users``). Every
dialect funnels raw table tokens through :func:`normalize_table_name` so the
rules live in one place and providers/consumers meet on the same key.
"""

from __future__ import annotations

import re

# A normalized table name: starts with a letter/underscore, then word chars
# (``$`` appears in Oracle/T-SQL identifiers). Anything else after stripping
# quotes is not a concrete table token (interpolation residue, operators).
_IDENT_RE = re.compile(r"^[a-z_][a-z0-9_$]*$")

# Schema names that carry no ownership signal: every Postgres table lives in
# ``public`` and every T-SQL table in ``dbo`` unless told otherwise, so a
# provider that writes the prefix and a consumer that omits it must still meet.
# Named schemas (``analytics.events``) are kept: they disambiguate for real.
_DEFAULT_SCHEMAS = frozenset({"public", "dbo"})

_QUOTE_CHARS = '"`'


def strip_quotes(token: str) -> str:
    """One identifier without its quotes (``"a"``, ```a```, ``[a]``) or the white space around it."""
    token = token.strip()
    if len(token) >= 2 and token[0] == "[" and token[-1] == "]":
        return token[1:-1]
    if len(token) >= 2 and token[0] == token[-1] and token[0] in _QUOTE_CHARS:
        return token[1:-1]
    return token


def split_qualified(raw: str) -> tuple[str | None, str]:
    """Split ``schema.table`` into ``(schema, table)``, unquoting each part.

    A three-part name (``db.schema.table``) keeps only the last two parts;
    the database qualifier never disambiguates within one workspace.
    """
    parts = [strip_quotes(p) for p in raw.split(".")]
    if len(parts) >= 2:
        return parts[-2] or None, parts[-1]
    return None, parts[0]


def normalize_table_name(raw: str) -> str | None:
    """Reduce a raw table token to its canonical match key, or ``None``.

    Lower-cases, strips quoting and default-schema prefixes, and keeps a named
    schema as ``schema.table``. Returns ``None`` for anything that is not a
    concrete identifier (interpolated fragments, temp tables, empty tokens) -
    a ``None`` here means "emit no contract", never "guess".
    """
    if not raw:
        return None
    schema, table = split_qualified(raw)
    table = table.lower().strip()
    if not table or table.startswith("#") or not _IDENT_RE.match(table):
        return None
    if schema:
        schema = schema.lower().strip()
        if schema in _DEFAULT_SCHEMAS or not _IDENT_RE.match(schema):
            schema = None
    return f"{schema}.{table}" if schema else table


# Database catalogs and migration-bookkeeping tables that no service owns as a
# cross-repo data contract. Skipping them on the consumer side keeps schema
# probes (``pg_*``, ``pg_catalog.*``, ``information_schema.*``, ``alembic_version``)
# out of unmatched ``no_provider`` diagnostics.
_SYSTEM_SCHEMAS = frozenset({"pg_catalog", "information_schema"})
_SYSTEM_TABLES = frozenset({"alembic_version"})
_SYSTEM_TABLE_PREFIXES = ("pg_",)


def is_system_table(table: str) -> bool:
    """True when a normalized *table* names a database catalog or bookkeeping table."""
    schema, _, bare = table.rpartition(".")
    if schema in _SYSTEM_SCHEMAS:
        return True
    return bare in _SYSTEM_TABLES or bare.startswith(_SYSTEM_TABLE_PREFIXES)


def snake_case(name: str) -> str:
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name).lower()


# The inflector rules Rails and Laravel share for the last word of a table name, first
# match wins. A word that ends in `s` is a plural already.
_UNCOUNTABLE = "equipment|information|rice|money|species|series|fish|sheep|news|police"
_PLURALS: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(pattern), plural)
    for pattern, plural in (
        (rf"(^|_)({_UNCOUNTABLE})$", r"\1\2"),
        (r"(^|_)person$", r"\1people"),
        (r"(^|_)(people|children|men|women)$", r"\1\2"),
        (r"(^|_)child$", r"\1children"),
        (r"(^|_)(wo)?man$", r"\1\2men"),
        (r"(quiz)$", r"\1zes"),
        (r"(matr|vert|ind)(?:ix|ex)$", r"\1ices"),
        (r"([^aeiouy]|qu)y$", r"\1ies"),
        (r"sis$", "ses"),
        (r"([ti])um$", r"\1a"),
        (r"(data|media|criteria)$", r"\1"),
        (r"(buffal|tomat|potat|her|ech)o$", r"\1oes"),
        (r"([lr])f$", r"\1ves"),
        (r"(li|wi|kni)fe$", r"\1ves"),
        (r"(alias|status|bus|virus|x|ch|ss|sh)$", r"\1es"),
        (r"s$", "s"),
        (r"$", "s"),
    )
)


def pluralize(name: str) -> str:
    """The plural of *name* (snake case), as Rails and Laravel name a table.

    Deliberate ceiling: the common rules, not each library's whole list. A word outside
    them yields a missed link, not a false one. Upgrade path: vendor an inflector.
    """
    for pattern, plural in _PLURALS:
        if pattern.search(name):
            return pattern.sub(plural, name, count=1)
    return name
