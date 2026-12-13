# repowise-postgres

Reads your production database's statement statistics (`pg_stat_statements`)
on a schedule and stores them in [repowise](https://github.com/repowise-dev/repowise)
as production `statement_stats` runs. Each statement is joined to the function
that issues it, so repowise ranks your functions by the database time they
cost in production, names a per-item statement in a loop as N+1, and checks a
fix in the next window.

It is the `evidence-source` named `postgres`. It only reads: one role that may
read statistics and nothing else, `SELECT` statements in a read-only
transaction, never a reset.

## Install

```bash
repowise plugins add postgres
repowise plugins check
```

`repowise plugins add` installs it where repowise runs (`uv tool`, `pipx`, a
virtualenv or conda) and lists the settings left. Restart your agent's MCP
server afterwards so it loads the plugin. A coding agent setting it up for you
follows the [agent runbook](https://github.com/repowise-dev/repowise/blob/main/plugins/repowise-postgres/AGENTS.md).

## Create a read-only role

An administrator runs this once, in the application's database. The role can
read statement statistics, and no table:

```sql
CREATE ROLE repowise_stats LOGIN PASSWORD '<password>';
ALTER ROLE repowise_stats SET default_transaction_read_only = on;
GRANT pg_read_all_stats TO repowise_stats;
```

`pg_stat_statements` must be loaded (`shared_preload_libraries =
'pg_stat_statements'`, then a restart) and created in that database
(`CREATE EXTENSION pg_stat_statements;`). Most managed Postgres services load
it already. If the extension lives in its own schema, also run
`GRANT USAGE ON SCHEMA <schema> TO repowise_stats;`.

## Configure and sync

In a repository repowise has indexed:

```bash
repowise config set-secret REPOWISE_PLUGIN_POSTGRES_URL   # paste the URL when asked
repowise sources sync --source postgres
```

The URL looks like `postgresql://repowise_stats:<password>@db.example.com:5432/app?sslmode=verify-full`.
`config set-secret` asks for it without showing it and saves it in the repository's git-ignored
`.repowise/.env`, and an exported variable of the same name wins over the
file. It never goes into a log or a message. `repowise update` runs the same sync after its own
work, and so does every later update. To run it on a schedule, call
`repowise sources sync` from cron or CI.

| Setting | Default | What it does |
|---|---|---|
| `REPOWISE_PLUGIN_POSTGRES_URL` | required | The read-only role's URL. A secret, saved with `repowise config set-secret` or exported |
| `plugins.postgres.workload` | `prod db` | The workload the runs are stored under |
| `plugins.postgres.role` | every role | Only the statements this database role ran, such as the application's own role |
| `plugins.postgres.min_window_hours` | `12` | The shortest window a sync stores |
| `plugins.postgres.allow_insecure` | `false` | Allow a remote host without TLS |

Set the plain ones with `repowise config set plugins.postgres.<name> <value>`.
Set them before the first sync: changing one starts again from a new baseline.

## What each sync stores

`pg_stat_statements` counts from its last reset, so a sync stores the
difference since the previous sync, and every run covers a real window:

- **The first sync** stores the counters as they are, a baseline from their
  last reset (PostgreSQL 14 and later name when that was) to now, and says so.
- **Each later sync** stores what ran since the one before. A statement that
  did not run in the window is left out.
- **A sync sooner than `min_window_hours`** after the last one stores nothing
  and prints one quiet line saying when the next window is due
  (`next window due in 7 h, after ...`), so frequent updates never store
  windows of a few minutes. It is not a failure: `sources sync --source
  postgres` exits 0 and `repowise update` prints no warning.
- **A reset between two syncs** starts that window at the reset.

Only the database in the URL is read, and only top-level statements (a
statement a database function runs is inside its caller's time already).
Rows of one statement for several roles add up to one entry. Statement text
is stored short with every literal value replaced by `?`, the same masking
`repowise evidence add` applies to a `pg_stat_statements` export. Each
sync's own few reads show up as statements no function issues.

Before PostgreSQL 17 a statement records no start of its own, so one the
server dropped and counted again since the last sync, with as many calls as
before, is read as a smaller difference. Before PostgreSQL 14 a reset is seen
only when a statement's count goes down. Keep `pg_stat_statements.max` above
the number of distinct statements to avoid drops.

Point it at one server. A sync that reaches another server or database than
the last one (a replica behind a load balancer, say) starts a new baseline
rather than subtract counters of another machine.

Then see what was stored and what it ranks:

```bash
repowise evidence status
repowise health
```

## Safety

- Every statement is a `SELECT`, plus three `SET LOCAL` settings (30 s per
  statement, 5 s for a lock, and a `search_path` of `pg_catalog` only, so no
  function from another schema runs in place of a built-in one), in a
  `READ ONLY` transaction that is rolled back. `pg_stat_statements_reset` is
  never called.
- A remote host needs TLS: with no `sslmode` in the URL the plugin requires
  it, and `sslmode=disable`, `allow` or `prefer` is refused unless
  `allow_insecure` is on. A host named only in `PGHOST`, `PGHOSTADDR` or a
  service file counts as remote, the environment cannot loosen the mode, and
  a session that ends up without TLS is closed before anything is read.
  `verify-full` also checks the server's certificate. A host on this machine
  is left as the URL says.
- The cursor kept between syncs holds statement ids and counters only, never
  statement text, the host or a credential.
- A refused login, a missing privilege or extension, or a server that does
  not offer TLS ends the sync with the reason and the fix. A server that is
  down or slow ends it as unavailable, and the next sync tries again.

## Develop

```bash
pip install -e ".[test]"
pytest
```

The tests run against a fake connection. To run them against a real Postgres
too, set `REPOWISE_POSTGRES_TEST_URL` (an administrator URL of a scratch
database with the extension) and `REPOWISE_POSTGRES_TEST_STATS_URL` (the
read-only role's URL).

How plugins work: the
[plugin guide](https://github.com/repowise-dev/repowise/blob/main/docs/reference/PLUGINS.md).
