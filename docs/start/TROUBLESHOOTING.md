# Troubleshooting

Find the symptom below and run the fix. Start with:

```bash
repowise doctor            # install, API keys, index drift, store health, wired agents
repowise doctor --repair   # fix what it safely can
repowise status            # what is indexed, and how far behind HEAD
```

`doctor --repair` updates an index that is behind HEAD (the code index only, no
model or paid embedding calls), reconciles drift between the database and the
search stores, re-registers a stuck Claude Code MCP entry, and refreshes the
config of every wired agent. Pages a model wrote, or a paid embedder reads, wait
for the next `repowise update`, which needs no repair first.

## Install

**`repowise: command not found` after install.** The install directory is not
on `PATH`.

- uv: `uv tool update-shell`, then open a new shell. `uv tool dir --bin` prints
  the directory.
- pipx: `pipx ensurepath`, then open a new shell.
- pip: add the scripts directory under `python3 -m site --user-base` (`bin` on
  macOS and Linux, `Scripts` on Windows) to `PATH`.

Agent hosts start `repowise` by name, so restart the host after fixing `PATH`.

**"Provider X requires the 'Y' package".** For `litellm`, install the extra
the way you installed repowise (`uv tool install 'repowise[litellm]'`,
`pipx inject repowise litellm`, or `pip install 'repowise[litellm]'`);
`repowise doctor` prints the exact command. Every other provider SDK ships
with repowise, so for them this means a broken or partial install:
`pip install <package>` clears it at once, and reinstalling repowise
(`uv tool install --reinstall repowise`, or
`pip install --force-reinstall repowise`) fixes the cause.

**Garbled symbols or encoding errors on Windows.** The CLI writes UTF-8 and
replaces glyphs the console cannot draw. If a wrapper script or an older shell
still fails, set `PYTHONIOENCODING=utf-8` before running it
(`$env:PYTHONIOENCODING = "utf-8"` in PowerShell).

## Indexing

**init was interrupted, or finished with pages missing.** A provider outage
or rate limit can fail individual pages while the run completes.
`repowise init --resume` writes only the pages that are absent and makes no
model call for the ones you have, even if you switched provider.

**Doctor reports zero pages.** A keyless run writes pages too. Zero pages
means the run did not finish (run `repowise init --resume`) or the repo is
Index only (run `repowise update --full`).

**`Cannot list the folder ...`.** The user running repowise may not open that
folder, so the run stops with exit code 1 and leaves the stored index as it
was, instead of treating the files in it as deleted. Restore read and search
access (`chmod u+rx <folder>`), or exclude the folder in `.repowiseIgnore`,
then run the command again. A folder git tracks nothing in, such as a
service's private data folder, is skipped with a warning. Without git, every
unlistable folder that is not excluded stops the run.

**Memory or time on a very large repository.** Options, roughly in order of
effect:

```bash
repowise init --yes --no-prose --mode fast   # Index only; `repowise update --full` adds the rest later
REPOWISE_PARSE_WORKERS=2 repowise init       # fewer parse processes, less memory
repowise init -x vendor/ -x 'generated/**'   # exclude what you never edit
repowise init --max-file-pages 2000          # cap file pages, highest importance first
```

The parse pool defaults to at most eight worker processes, and lowering the
count is the most direct memory lever.

**Indexing one directory of a large repository.** When you index a
subdirectory of a larger git repository, git history is recorded for that
directory only, and co-change partners outside it are not recorded. Set `REPOWISE_GIT_SCOPE=repo` to record the whole repository, then
rebuild with `repowise init --force`.

**An update spends minutes after the files are already indexed.** After an
update, repowise scans recent commits for what each did to code health. A
commit that touches more than 300 files is skipped. Change the limit with
`REPOWISE_COMMIT_HEALTH_MAX_FILES` (`0` removes it), or turn the scan off with
`REPOWISE_COMMIT_HEALTH_COMMITS=0`. An update on a `--mode fast` index does
not run the scan.

**Is the index finished when `repowise init` returns?** Yes. Nothing writes
`.repowise/wiki.db` after init exits, so it is safe to archive or cache at
once. Commits init did not scan for health are scanned by the next
`repowise update`.

**An update of a very large repository takes as long as the first index.**
Every update reads the repository and runs repo-wide analysis. In most
languages a body-only edit updates the graph in place. Larger edits can rebuild
it. `state.json` says
which ran, under `graph_update`. Set `REPOWISE_INCREMENTAL_GRAPH=0` to always
rebuild. Which edits are patched, per language:
[updating the graph after an edit](../architecture/graph-algorithms.md#updating-the-graph-after-an-edit).

**Where did a slow update spend its time?** An update of one repository
that takes over a minute ends with its longest steps, up to three, and the
reason when it rebuilt the graph. `state.json` keeps every step of the last run: `phase_timings` in seconds,
`phase_cpu_seconds` as processor time (without `git` and worker processes) and
`pages_rendered`. Steps can nest, so compare each with `run`, not with the sum.

**"The index at ... is damaged and cannot be read."** SQLite cannot read
`.repowise/wiki.db`. Move `wiki.db`, `wiki.db-wal` and `wiki.db-shm` (those
that exist) to another folder, then run `repowise init` again. Wiki pages and
decisions stored only in that file are not carried over. With `--format json` a
command prints this as `error` and `remedy`. `risk` and the gates, which also
answer without an index, name the damage on stderr and go on.

**Indexing cost more than expected.** `repowise init --dry-run` shows the
estimate without writing a wiki, `--test-run` generates for the top 10 files
only, and `--skip-tests --skip-infra` narrows scope. Lower `--concurrency` if
you hit provider rate limits.

## Answers

**The agent does not see the repowise tools.** Restart the host, since most read MCP
config only at startup. Then `repowise doctor --repair`, then re-run
`repowise agents add --target=<id> --yes` for your host.

If that host's `Agent:` row in `repowise doctor` warns that `repowise` is not
on PATH, the host cannot start the server. Run the fix the row gives
(`uv tool update-shell`, `pipx ensurepath`, or activate the virtual
environment), then restart the host. `repowise agents refresh` repoints a
pinned path that no longer exists.

**Codex does not see the repowise tools.** Codex ignores the project's
`.codex/config.toml` until you trust the folder. Run `codex` once in the
repository and trust it, then restart Codex. `codex mcp list` should then show
`repowise`. See [Codex](../agent/CODEX.md).

**The agent answers from an old version of the code.** Every MCP response
carries the indexed commit and warns when it trails `HEAD`. Run
`repowise update`. To stop it recurring, keep the post-commit hook `init`
installs (`repowise hook install` puts it back) or run `repowise watch`. See
[Auto-Sync](../scale/AUTO_SYNC.md).

**An empty result.** Empty means "not found in what was analyzed". An empty
caller list comes with a `*_basis` field saying how much of that language's
calls the graph resolved, and `_meta.degraded` means part of the index failed
to load. Read those before concluding nothing calls a symbol.

**Semantic search returns nothing, or warns `embedder.mock_active`.** No real
embedder is configured, so search is full-text only. Set `REPOWISE_EMBEDDER`
(for example `gemini`, `openai` or `ollama`) and rebuild the vector store with
`repowise reindex`. `reindex` makes embedding calls only, no LLM calls, and
also repairs a corrupted vector store.

**`update` says "Search vectors left unchanged".** The index was refreshed, but
this run could not set up the embedder that built the vectors. Set its API key,
or install its package. The next `repowise update` embeds the pages that
changed. Until then, full-text search covers them.

## FAQ

**Do I need an API key?** No. Without one, repowise builds the graph, git
history, code health, dead code, change risk and a full wiki rendered from
structure. Every MCP tool works; `get_answer` and `search_codebase` answer
from the structural pages. A key, or a keyless provider such as `ollama`,
`claude_cli` or `codex_cli`, adds model-written subsystem pages, decision
mining, written answers from `repowise ask` and dashboard chat. `ask` uses a key
once it is set up: `repowise config set provider <name>`.

**Where does the key go?** In `.repowise/.env`, which is gitignored.
`generate`, `update` and the MCP server load it. `repowise init` saves the key
it ran with there unless you pass `--no-save-key`.

**Will `--yes` spend money?** Only if you chose a model: `--provider`,
`--model`, `--prose` or a configured provider. A key that is only set in the
environment is named, not used. `repowise init --yes --no-prose` never calls a model.

**The dashboard shows no repositories.** The API and the dashboard must use
the same database. Check `REPOWISE_DB_URL` on the API and `REPOWISE_API_URL`
on the dashboard. `repowise serve` runs both together, so this only comes up
when you run them separately.

**How do I remove repowise?** `repowise uninstall --dry-run` lists everything
it wrote; `repowise uninstall` asks what to remove. The index is not selected
by default because rebuilding it is the expensive part.

## Still stuck?

Ask on [Discord](https://discord.gg/cQVpuDB6rh), or open an issue on
[GitHub](https://github.com/repowise-dev/repowise/issues) with the output of
`repowise doctor`.
