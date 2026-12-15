# AGENTS.md

This package is the repowise plugin `repowise-postgres`: the `evidence-source`
named `postgres`. It reads `pg_stat_statements` once per sync and stores the
statements that ran since the previous sync as a production
`statement_stats` run. README.md is the user's guide; this file is for an
agent that sets it up or changes it.

## Set it up for a user

1. `repowise plugins add postgres --yes` (it installs into the environment
   repowise runs from; exit 3 means a person runs the command it prints),
   then `repowise plugins check` must list `pass` for `evidence-source:postgres`.
   Ask the user to restart your MCP server so it loads the plugin.
2. Ask the user (or their database administrator) to create the read-only
   role in README.md. Never create roles, grant privileges or change the
   database yourself, and never ask for a superuser's URL.
3. The user runs `repowise config set-secret REPOWISE_PLUGIN_POSTGRES_URL` in
   their own terminal and pastes that role's URL. Do
   not write the URL into any file, command history you keep, or message.
4. In an indexed repository (`repowise init` first if there is no
   `.repowise` folder): `repowise sources sync --source postgres`. The first
   sync says it stored a baseline. `repowise evidence status` lists the run
   under the `prod db` workload with its window.
5. If the sync is refused, its message names the fix (the role SQL, the
   extension, TLS). `repowise plugins` lists any setting still missing, with
   the command that sets it.

## Change it

- `src/repowise_postgres/snapshot.py` holds every statement sent to the
  database. Keep it to `SELECT` plus the three `SET LOCAL` settings, inside the
  read-only transaction that is rolled back. Never add a write, a reset or a
  function call with side effects. `tests/test_source.py` checks every
  statement the source sends.
- `src/repowise_postgres/window.py` turns cumulative counters into a window
  and keeps the cursor. The cursor holds ids and numbers only.
- Statement text goes through `repowise.core.evidence.format_v1.masked_statement`,
  the core reader's own masking. Do not write another.
- Keep the URL and password out of every exception message: map driver
  errors through `snapshot.classify`.
- Settings are declared in `__init__.py` with `plugin_setting`. A new one goes
  in `SETTINGS`; the README table lists each.

## Verify

```bash
pip install -e ".[test]"
repowise plugins check
pytest
```

With a scratch Postgres that has the extension, set
`REPOWISE_POSTGRES_TEST_URL` and `REPOWISE_POSTGRES_TEST_STATS_URL` (see
README.md) and `pytest` also runs the two tests against it.
