"""Conservative PostgreSQL adoption for databases missing Alembic history (#3066)."""

from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING

from sqlalchemy import text

if TYPE_CHECKING:
    from sqlalchemy import Connection

REVISION = "0167"

# Compare the entire catalog as a unit. Names alone cannot distinguish e.g. a
# stale FTS expression or a vector column with the wrong dimensions. Use names
# and deparsed definitions rather than OIDs, which differ between databases.
_CATALOG = """
WITH tables AS (
    SELECT oid, relname, relkind, relpersistence, relrowsecurity, relispartition
    FROM pg_catalog.pg_class
    WHERE relnamespace = 'public'::regnamespace
      AND relkind IN ('r', 'p', 'f') AND relname <> 'alembic_version'
)
SELECT 'tables', relname, json_build_array(relkind, relpersistence, relrowsecurity,
                                           relispartition)::text FROM tables
UNION ALL
SELECT 'columns', t.relname, json_build_array(a.attname,
       format_type(a.atttypid, a.atttypmod), a.attnotnull, a.attidentity, a.attgenerated,
       a.attcollation::regcollation::text, pg_get_expr(d.adbin, d.adrelid))::text
FROM tables t JOIN pg_attribute a ON a.attrelid = t.oid
LEFT JOIN pg_attrdef d ON d.adrelid = t.oid AND d.adnum = a.attnum
WHERE a.attnum > 0 AND NOT a.attisdropped
UNION ALL
SELECT 'constraints', t.relname, json_build_array(c.conname, pg_get_constraintdef(c.oid),
       c.convalidated)::text
FROM tables t JOIN pg_constraint c ON c.conrelid = t.oid
UNION ALL
SELECT 'indexes', t.relname, json_build_array(pg_get_indexdef(i.indexrelid),
       i.indisvalid, i.indisready, i.indislive)::text
FROM tables t JOIN pg_index i ON i.indrelid = t.oid
UNION ALL
SELECT 'triggers', t.relname, pg_get_triggerdef(g.oid)
FROM tables t JOIN pg_trigger g ON g.tgrelid = t.oid WHERE NOT g.tgisinternal OR g.tgenabled <> 'O'
UNION ALL
SELECT 'sequences', sequencename, json_build_array(data_type, start_value, min_value,
       max_value, increment_by, cycle, cache_size)::text
FROM pg_sequences WHERE schemaname = 'public'
"""


def _catalog(connection: Connection) -> dict[str, str]:
    groups: dict[str, list[tuple[str, str]]] = {}
    for kind, table, definition in connection.execute(text(_CATALOG)):
        groups.setdefault(kind, []).append((table, definition))
    return {
        kind: hashlib.sha256(json.dumps(sorted(rows)).encode()).hexdigest()
        for kind, rows in groups.items()
    }


# PostgreSQL 16, revision 0167. Generate with _catalog on disposable databases
# as described in packages/core/alembic/README.md. Never learn these from the
# database being upgraded. Each allowed profile is a complete match.
_MIGRATED = {
    "tables": "cbc2e7743354d7aa1414f1ff369e28d4cdfdc02fbd8688368013683e43333df3",
    "columns": "4be3ff690b37085b173748808680626ccbe1a9d51052250950bf48043f44568b",
    "constraints": "3c75e298a2098e1851030158103033c5d4e72290c002aecac234e87f62b1c246",
    "indexes": "de71db569b688cd3a6d94ee7528362b673e68c268b4d0d37347212b459d34cbd",
    "sequences": "6c2377e2013040ef73c1df0b4dcb3a23fa071071c76ac5061d367a237ee81125",
}
_RECONCILED = {
    **_MIGRATED,
    "columns": "b5100619f42f6bbef5df7bf8f494806eb5361b419b2fbbaf380564cfb345cc55",
    "indexes": "6d7b4af5b512409b35f6b902bdb7f323b201498b7bf04b0148e8ac4c23c0f191",
}
_SUPPLEMENTED = {
    **_MIGRATED,
    "columns": "9c67467ef0b1cc7e65a8d5effa63722092d4218b6b51bafd5cd5eb1f964bfb7f",
    "constraints": "cb4850c0c662debf50cdcfea7d0c331cf187d2bb8983c6e7d76691b9531d6fa9",
    "indexes": "6d7b4af5b512409b35f6b902bdb7f323b201498b7bf04b0148e8ac4c23c0f191",
}

# These are read-only checks. Reject ambiguous rows rather than reapplying a
# historical UPDATE that could overwrite newer classifications or user data.
_PENDING = {
    "0077": """SELECT 1 FROM security_findings WHERE snippet <> '' AND kind IN
        ('hardcoded_password', 'hardcoded_secret', 'public_env_secret', 'aws_access_key',
         'github_token', 'slack_token', 'google_api_key', 'stripe_key', 'private_key_pem')""",
    "0091": """SELECT 1 FROM graph_nodes WHERE is_entry_point AND NOT is_reachability_root""",
    "0109": """SELECT 1 FROM git_commits WHERE attribution IS NULL
        OR attribution NOT IN ('agent', 'human_attested', 'unknown')
        OR (agent_name IS NOT NULL AND attribution <> 'agent')
        UNION ALL SELECT 1 FROM git_metadata
        WHERE attribution_known_count < agent_commit_count
           OR attribution_known_count > commit_count_total
           OR (attribution_known_count = 0 AND agent_authored_pct IS NOT NULL)
           OR (attribution_known_count > 0 AND (agent_authored_pct IS NULL OR
               abs(agent_authored_pct - agent_commit_count::float / NULLIF(attribution_known_count, 0)) > 0.000001))""",
    "0114": """SELECT 1 FROM health_findings WHERE biomarker_type = 'bumpy_road'
        UNION ALL SELECT 1 FROM git_commit_health_findings WHERE biomarker_type = 'bumpy_road'
        UNION ALL SELECT 1 FROM performance_opportunities WHERE biomarker_type = 'bumpy_road'
        UNION ALL SELECT 1 FROM refactoring_suggestions WHERE source_biomarker = 'bumpy_road'
        UNION ALL SELECT 1 FROM refactoring_opportunities WHERE lead_biomarker = 'bumpy_road'""",
}


def _lock_baseline_tables(connection: Connection) -> None:
    """Lock the candidate tables and validate any empty version table."""
    names = connection.scalars(
        text("""
        SELECT relname FROM pg_class WHERE relnamespace = 'public'::regnamespace
        AND relkind IN ('r', 'p', 'f') ORDER BY relname
    """)
    ).all()
    if len(set(names) - {"alembic_version"}) != 90:
        raise RuntimeError("Expected 90 application tables at 0167.")
    quote = connection.dialect.identifier_preparer.quote_identifier
    tables = ", ".join("public." + quote(name) for name in names)
    connection.exec_driver_sql(f"LOCK TABLE {tables} IN SHARE ROW EXCLUSIVE MODE NOWAIT")
    if connection.scalar(
        text("SELECT to_regclass('public.alembic_version') IS NOT NULL")
    ) and not connection.scalar(
        text("""
        SELECT count(*) = 1 AND bool_and(a.attname = 'version_num'
            AND format_type(a.atttypid, a.atttypmod) = 'character varying(32)'
            AND a.attnotnull AND NOT c.relrowsecurity AND c.relkind = 'r'
            AND c.relpersistence = 'p' AND NOT c.relispartition
            AND NOT c.relhasrules AND NOT c.relhastriggers
            AND EXISTS (SELECT FROM pg_constraint k WHERE k.conrelid = c.oid
                        AND k.contype = 'p' AND k.conkey = ARRAY[a.attnum]))
        FROM pg_class c JOIN pg_attribute a ON a.attrelid = c.oid
        WHERE c.oid = 'public.alembic_version'::regclass
          AND a.attnum > 0 AND NOT a.attisdropped
    """)
    ):
        raise RuntimeError("Unexpected alembic_version definition.")


def verify_baseline(connection: Connection) -> None:
    """Verify a pinned snapshot while holding write locks until the stamp commits."""
    if connection.scalar(text("SELECT current_schema()")) != "public":
        raise RuntimeError("Automatic verification supports only the public schema.")
    # Resolve historical data queries only against the schema we inspect.
    connection.exec_driver_sql("SET LOCAL search_path = public, pg_temp")
    if connection.scalar(
        text("""
        SELECT EXISTS (
            SELECT FROM pg_class WHERE relname = 'alembic_version'
            AND relnamespace <> 'public'::regnamespace
        )
    """)
    ):
        raise RuntimeError("Found Alembic history in another schema. Check search_path.")
    if not connection.scalar(
        text("""
        SELECT EXISTS (
            SELECT FROM pg_extension e JOIN pg_depend d
              ON d.refclassid = 'pg_extension'::regclass AND d.refobjid = e.oid
            JOIN pg_attribute a ON a.atttypid = d.objid
            WHERE e.extname = 'vector' AND d.classid = 'pg_type'::regclass
              AND d.deptype = 'e' AND a.attrelid = to_regclass('public.wiki_pages')
              AND a.attname = 'embedding' AND NOT a.attisdropped
        )
    """)
    ):
        raise RuntimeError("Missing pgvector extension or wiki_pages.embedding.")
    _lock_baseline_tables(connection)
    actual = _catalog(connection)
    profiles = (_MIGRATED, _RECONCILED, _SUPPLEMENTED)
    if actual not in profiles:
        differences = [
            sorted(k for k in actual.keys() | p.keys() if actual.get(k) != p.get(k))
            for p in profiles
        ]
        closest = min(differences, key=len)
        raise RuntimeError("Schema differs from 0167 in " + ", ".join(closest))
    # CASE stops at the first pending revision in migration order.
    checks = " ".join(
        f"WHEN EXISTS ({query}) THEN '{revision}'" for revision, query in _PENDING.items()
    )
    pending = connection.scalar(text(f"SELECT CASE {checks} END"))
    if pending:
        raise RuntimeError(f"Data requires review for migration {pending}.")
