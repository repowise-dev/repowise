# PostgreSQL databases without Alembic history

RepoWise startup runs `init_db()`. A database created this way can contain
repository and index data without an Alembic version. An online upgrade
would start at `0001` and try to create `repositories` again. The guard in
`env.py` stops before that step. It also checks for initial tables or
version history that resolve outside the target schema. If the target looks
empty, another schema containing both `repositories` and `wiki_pages`
also stops initialization to prevent a duplicate installation.

## Investigate a stopped upgrade

Run these queries with the migration job's connection and role, then compare
the results with the application's connection.

```sql
SELECT current_database(), current_user, current_schema(), current_schemas(true);
SELECT schemaname, tablename FROM pg_tables
WHERE tablename IN ('repositories', 'wiki_pages', 'alembic_version')
ORDER BY schemaname, tablename;
```

Check the version rows in the intended schema. If the job points to the
wrong database or schema, correct its connection settings before retrying.
If the application relies on normal startup reconciliation, it can keep
using that path. The guard applies to the separate Alembic job.

## Automatic recovery

Back up the database, stop writers and rehearse the upgrade on a copy.
For online PostgreSQL upgrades targeting 0167 or a descendant, an empty
or absent version table allows automatic recovery only in `public`.
The job takes write-excluding table locks with `NOWAIT`. If a writer holds
a conflicting lock, let it finish before retrying.

The job compares catalog fingerprints for tables, columns and defaults,
constraints, indexes and sequences. It checks pgvector ownership and rejects
unexpected triggers, disabled foreign key checks and ambiguous history.
An existing empty version table must be a permanent, logged table. It scans for unresolved credential
snippets (0077), inconsistent reachability flags (0091), missing or inconsistent
attribution (0109) and the old biomarker name (0114). Conservative checks
can reject valid newer rows. Review them without overwriting newer values.

On a complete match, Alembic records exactly `0167` and runs any remaining
upgrades in the same transaction. A failure rolls back the stamp. On a
mismatch the job stops without modifying the schema or data. Investigate
the reported category against a separate database upgraded to `0167`.
A different PostgreSQL version or unrelated tables can also change the
fingerprints. Do not bypass the checks by stamping head.

## Startup-only databases

A plain `init_db()` database lacks pgvector and migration-owned indexes.
For the exact startup layout described below, [supplement_0167.sql](supplement_0167.sql)
contains the corresponding additive DDL. It is never executed automatically.
Review the SQL and compare the schema first. The indexes can block writes.
Apply only on a verified copy with pgvector available, using a single transaction
(`psql -X -1 -v ON_ERROR_STOP=1 -f supplement_0167.sql` from this directory
with the intended connection configured). Then run `alembic upgrade head`
twice from `packages/core`, checking that repository and index data survive.
The DDL and the subsequent upgrade are separate transactions.

## Reproducing the reference fingerprints

Use three new PostgreSQL 16 databases at commit `d9d288496`. Build the
first with `alembic upgrade 0167`, the second with the same upgrade followed
by `init_db()`, and the third with `init_db()` followed by the supplement.
Run `repowise.core.persistence.postgres_baseline._catalog` on each synchronous
SQLAlchemy connection (or via `await conn.run_sync(_catalog)`). These correspond
to `_MIGRATED`, `_RECONCILED` and `_SUPPLEMENTED`. Review the catalog differences
and data migrations before adding any new profile. Never use an unverified
production database as the reference.

## Comparison at revision 0167

On PostgreSQL 16.2 with pgvector available, two empty databases at commit
`d9d288496` produced the following catalog differences. One ran only
`init_db()`, the other only `alembic upgrade 0167`. Counts exclude the
Alembic version table and its index.

| Object | Only in Alembic | Only in startup |
| --- | --- | --- |
| Application tables | 0 | 0 |
| Columns | 1 | 15 |
| Server defaults | 323 | 0 |
| Index definitions | 34 | 8 |
| Foreign keys | 0 | 1 |

Both paths created 90 application tables. Alembic added the vector extension,
`wiki_pages.embedding vector(1536)`, the GIN index `idx_wiki_pages_fts` and
33 additional btree indexes. Startup added a foreign key from
`security_findings.repository_id` to `repositories.id`. For example,
`repositories.default_branch` has a server default in Alembic and a Python
default in the startup model. These differences explain why a successful
startup alone cannot justify stamping `0167`.

See [issue #3066](https://github.com/repowise-dev/repowise/issues/3066).
