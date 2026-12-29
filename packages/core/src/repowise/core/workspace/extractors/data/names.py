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
# out of unmatched ``no_provider`` diagnostics. ``sys`` is the SQL Server catalog
# (``sys.master_files``, ``sys.tables``) and MySQL's diagnostic schema;
# ``performance_schema`` is MySQL's. PostgreSQL does not reserve ``sys``, so a user
# schema of that name loses its consumer contracts; a ``sys_`` table or a ``sys``
# column is still read. MySQL's ``mysql`` schema is left out: it is no catalog
# another engine shares, and a user schema may carry that name.
_SYSTEM_SCHEMAS = frozenset({"pg_catalog", "information_schema", "sys", "performance_schema"})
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


def pluralize(name: str) -> str:
    """Naive English pluralization, matching the common ActiveRecord cases.

    Deliberate ceiling: irregular nouns (person/people) are wrong here and
    yield a missed link, not a false one. Upgrade path: vendor a real
    inflector if Rails smoke tests show it matters.
    """
    if name.endswith(("s", "x", "z", "ch", "sh")):
        return name + "es"
    if name.endswith("y") and len(name) > 1 and name[-2] not in "aeiou":
        return name[:-1] + "ies"
    return name + "s"
