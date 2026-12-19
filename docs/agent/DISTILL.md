# Distill: index-aware output distillation

Use distill to stop your coding agent spending its context on output it never
needed: 300 lines of passing tests around 4 failures, a full `git log`, a
60k-token diff to review one hunk. Distill compresses that output before the
agent reads it. Errors come first, structure is kept, and everything dropped
can be restored.

Distill reuses what the index already knows (symbol bounds, graph centrality,
hotspots) to decide what to keep. It needs no LLM key, and its filters work on
repos with no index.

```bash
repowise distill pytest -x        # run pytest, print a compact errors-first rendering
repowise expand a1b2c3d4e5f6      # restore anything that was omitted
repowise saved                    # tokens and dollars saved so far
```

**Guarantees** (enforced by the engine and asserted by tests):

- **Errors survive.** Every line classified as an error or failure in the raw
  output appears in the distilled rendering.
- **Reversible.** Raw output is stored before any marker is printed, and
  `repowise expand <ref>` returns it byte-for-byte.
- **Fallback to raw.** A filter error, a storage failure or a rendering that is
  not smaller prints the original output unchanged.
- **Net-positive only.** Output is distilled only when it gets smaller, marker
  included. Small outputs pass through untouched.
- **Exit codes preserved.** `repowise distill <cmd>` is a drop-in wrapper for
  scripts and agent tool calls.

---

## The surfaces

### 1. `repowise distill <cmd>`: the executor

Runs the command (shell semantics preserved), captures stdout and stderr, picks
a filter by command shape and then by content, and prints the compact
rendering. These filters ship:

| Filter | Commands | What it keeps |
|---|---|---|
| `test_output` | pytest, jest, vitest, cargo test, go test | failures, assertion details and the summary. Runs of passes collapse |
| `build_output` | npm/tsc/cargo/go builds | errors and warnings grouped, without progress and boilerplate |
| `lint_output` | eslint/biome, ruff/flake8/mypy, clippy, golangci-lint | errors verbatim, warnings grouped by rule id with counts and file:line anchors, fixable totals |
| `install_output` | pip, uv, poetry, npm/pnpm/yarn install, cargo install, brew, bundle, composer | what changed and the final summary. An all-satisfied run collapses to `install: ok (no changes)` |
| `infra_plan` | `terraform`/`tofu plan`, `helm diff`, `helm upgrade --dry-run` | the plan summary and the resources that change. A no-op collapses to `plan: no changes` |
| `git_status` | `git status` | porcelain-style compact status |
| `git_log` | `git log` | recent subjects and counts |
| `git_diff` | `git diff`/`show`, `git log -p`, `gh pr diff` | every changed line and hunk header. Unchanged context, lockfiles and generated files fold to one line each. A very large diff keeps hunks for the most-changed files and lists the rest with counts (`--stat` output has its own `git_diff_stat` filter) |
| `search_results` | grep / rg floods | digest grouped by file, with per-file counts and anchors |
| `file_listing` | ls / tree / find | grouped tree rendering |
| `file_read` | `cat <file>` of an indexed source file of 300+ lines and 5 KB+, unchanged since the last index | the file's outline (every indexed symbol with its line range) and its first lines, under 4 KB. The same `cat` again right after runs raw |
| `logs` | anything log-shaped | template collapse with counts (timestamps and ids normalized) |

Dropped content goes to the omission store and is referenced inline:

```
[repowise#a1b2c3d4e5f6: 230 lines omitted (~6.1k tokens); restore: repowise expand a1b2c3d4e5f6]
```

#### Diagnostics as JSON: `--format json [--file PATH ...]`

Before changing a file, an agent can ask for that file's compiler, type-checker
or linter diagnostics as records. Repowise parses what the tool prints (tsc,
MSBuild/dotnet, mypy, eslint, ruff, flake8, clippy/rustc, golangci-lint, and
gcc/clang/javac/go `path:line[:col]:` lines). It runs no compiler of its own.
`--file` (repeatable) keeps only those files. The exit code is the wrapped
command's own, and nothing is written to the omission store.

```
$ repowise distill --format json --file src/app.ts -- npx tsc --noEmit
{"status": "errors", "source": "tsc", "exit_code": 2, "diagnostics": [{"file": "src/app.ts", "line": 3, "col": 7, "severity": "error", "code": "TS2322", "source": "tsc", "message": "Type 'string' is not assignable to type 'number'."}]}
```

`status` is one of:

- `clean`: no records (or, with `--file`, none in those files).
- `errors`: at least one record of any severity, linter warnings included, so
  check each record's `severity` and the `exit_code`.
- `unavailable`: the tool was not found, and `reason` says why.
- `unparsed`: a non-zero exit with nothing recognized. Re-run without
  `--format json`.

Paths come back relative to the git checkout the command ran in. A record's
`source` is the format it was read as: `concise` (ruff/flake8), `ruff_full`,
`clippy`, `gnu` (gcc/clang/swift/javac/go), `tsc`, `msbuild`, `mypy`, `eslint`
or `golangci`.

### 2. `repowise expand <ref>`: the reversal

```bash
repowise expand a1b2c3d4e5f6              # full original output
repowise expand a1b2c3d4e5f6 -q "FAILED"  # only the matching lines
repowise expand "[repowise#a1b2...]"      # a pasted whole marker works too
```

It looks in the current repo's store first, then the user-level store. MCP
clients without a shell resolve the same refs with
`get_symbol("repowise#<ref>")` (see [MCP](#5-mcp-response-budget-_metaomitted)).

### 3. The command-rewrite hook (Claude Code + Codex)

A PreToolUse hook rewrites noisy agent commands: `pytest -x` becomes
`repowise distill pytest -x`. Read-only commands such as `git status` run
without a prompt. Tests, builds and installs follow your own Claude Code rules
for the command as written (see [Permissions](#permissions)).

`repowise init` installs the Claude Code hook by default: an interactive run
asks (default yes), and `--yes` installs it and prints how to turn it off. A
run with no terminal (an agent or CI) installs it only with `--yes` or
`--distill-hook`, since the hook is user-level. `--no-distill-hook` and `--no-editor-setup` leave it
off, and a repo that opted out stays off. The Claude Code plugin ships the same
hook. The Codex and Cursor entries are opt-in. To manage it yourself:

```bash
repowise hook rewrite install
repowise hook rewrite status
repowise hook rewrite uninstall    # removes only the repowise entries
```

The hook covers both Claude Code shell tools, Bash and (on Windows) PowerShell.

**Codex.** When `~/.codex` exists, `install` also adds an entry to
`~/.codex/hooks.json`, which covers every repo. Run `/hooks` inside Codex to
trust it. Two limits come from Codex's hook protocol:

- Codex applies a PreToolUse rewrite only from **version 0.137**. On older
  builds the entry is skipped, and `repowise hook rewrite status` says what
  your build can do.
- Codex cannot show a rewritten command for approval, so only a rewrite that
  resolves to `allow` fires. Anything that would ask passes through unchanged.

`install` also maintains an "Output Distillation" section in the repo's
`AGENTS.md` that teaches the agent to run `repowise distill <cmd>` itself and
to `repowise expand` markers instead of re-running commands. This works on
every Codex version. `uninstall` removes the section and restores your
`AGENTS.md` byte-for-byte.

**Cursor.** When `~/.cursor` exists, `install` also adds a `preToolUse` entry
(matcher `Shell`) to `~/.cursor/hooks.json`, beside your own hooks. As under
Codex, only a rewrite that resolves to `allow` fires.
`repowise agents add --target=cursor --scope=user` writes the same entry.

#### What runs without a prompt

When none of your Claude Code rules covers a command, its rewrite runs without
a prompt only when every command in it is read-only:

- `git status`, `git log`, `git diff`, `git show`, `gh pr diff`
- `grep`, `rg`, `git grep`, and `ls`, `tree`, `find`, `fd`, `git ls-files`
- `tail`, `cat` of a log, `docker logs`, `kubectl logs`, `journalctl`, and a
  single-file `cat`
- `tsc --noEmit`

Everything else the hook recognizes runs project code or writes (test runners,
linters, builds, installs, `terraform plan`). Those are still rewritten, and
the agent asks you first. An allow rule for the original command, such as
`Bash(pytest:*)`, keeps them distilled without a prompt.

A read-only command asks too when it names a path outside the repo, runs
through an environment prefix, a path or a wrapper (`FOO=1 git log`,
`npx tsc`), redirects to a file, or carries a flag that writes or runs a
program (`git diff --ext-diff`, `rg --pre`, `find -fprint`). A chain runs
without a prompt only when every part does, so `git status && pytest` asks
unless you allow `pytest`.

#### What is never rewritten

- substitution (backticks, `$()`), redirections to files and background `&`
- watch and follow modes (`--watch`, `tail -f`)
- trivial commands on the ignore list, and commands already prefixed
- PowerShell-native constructs (cmdlets, `& "path"`, backtick continuations)
  and PowerShell aliases such as `ls`, `cat` and `find`
- commands in repos that have not opted into repowise (no `.repowise/` upward)
- on Windows, any command containing `|`, `&`, `;`, `<`, `>` or a backtick

On macOS/Linux a chain (`&&`, `||`, `;`) or pipeline is rewritten as one quoted
command when every part is recognized, inert (`cd`, `echo`), a read-only
`cat`/`sed`/`wc`/`sort`, or a stdin filter after a pipe. A single pipe into
`head`, `tail`, `grep` or `rg` runs inside distill's own shell
(`pytest -q | head -50` becomes `repowise distill "pytest -q | head -50"`).
Shell characters inside quotes are text, so `pytest -k "a|b"` is rewritten. An
unrecognized shape is always left alone.

#### Permissions

Claude Code matches its permission rules against the command a hook returns,
so a rule written for `make` does not match `repowise distill make`. The hook
therefore applies your Claude Code rules to the command as written:

| Your rules for the original command | What the hook does |
|---|---|
| A `deny` or `ask` rule matches any part | Leaves the command alone, so your rule decides it |
| Every part is covered by an `allow` rule or read-only | Rewrites it and allows it: `pytest -x && git status` with `Bash(pytest:*)` allowed runs without a prompt |
| Any part is neither | Rewrites it and asks you, in a mode that prompts (see below) |

A rewrite never prompts more than your permission mode would. In `default`,
`acceptEdits` and `plan`, the rewrite of an uncovered command asks. In `auto`
and `dontAsk` the hook leaves that command alone. In `bypassPermissions` the
rewrite is allowed.

Rules come from the same files Claude Code reads: `~/.claude/settings.json`
(or `$CLAUDE_CONFIG_DIR`), the project's `.claude/settings.json` and
`.claude/settings.local.json`, and the managed policy. To keep tests and builds
distilled without a prompt, allow them:

```jsonc
// ~/.claude/settings.json
"permissions": {
  "allow": ["Bash(pytest:*)", "Bash(npm run build:*)"]
}
```

A repo's `.repowise/config.yaml` arrives with every clone, so it can only make
things stricter: `permission: ask` (globally or per family) asks even for an
allowed command, and `off` stops rewriting. An `allow` there is ignored, and
`repowise doctor` warns about it.

**The distill prefix rule.** If the agent runs `repowise distill` itself, this
rule lets those calls run without a prompt:

```jsonc
// ~/.claude/settings.json
"permissions": {
  "allow": [
    "Bash(repowise distill:*)",
    "PowerShell(repowise distill:*)"
  ]
}
```

`repowise hook rewrite install --allow-rule` adds it for you. The hook itself
does not need it.

Per-repo behavior lives under `distill.commands` in `.repowise/config.yaml` (see
[Configuration](#configuration)). Declining the `repowise init` prompt writes
`distill.commands.enabled: false`, so a hook installed globally from another
repo stays inert in this one. A multi-repo workspace `init` asks once and
records the answer in every selected repo, and `repowise hook rewrite install
-w` re-enables them all later.

`repowise init` also adds a short "Output Distillation" section to the managed
`CLAUDE.md`, so any agent can use distill voluntarily, hook or no hook.

### 4. Read intelligence: skeletons and stale-read notices

The index knows every symbol's line bounds, so repowise can render a **file
skeleton**: every signature, the imports, and the bodies of only the most
central symbols:

```
get_context(["src/big_module.py"], include=["skeleton"])
```

The PostToolUse hook adds passive read surfaces (details in
[HOOKS.md](HOOKS.md#posttooluse-enrichment-on-tool-calls)):

- **Skeleton replacement** (`hooks.read_skeleton`, on with the rewrite hook):
  an unbounded `Read` of a large indexed file is served as its skeleton, once
  per file per session.
- **Re-read collapse** (`hooks.read_reread`, on with the rewrite hook): a
  `Read` of a range this session already read, unchanged, is served as a short
  notice. Never twice in a row, so one more Read always returns content.
- **Stale-read notice**: after an `Edit`/`Write`, a later `Read` of the same
  file warns that earlier excerpts predate the edit.
- **Search digest** (`hooks.search_digest: true`): grep floods of 50 or more
  lines are served as a digest grouped by file and ordered by graph centrality.

### 5. MCP response budget: `_meta.omitted`

MCP tool responses are token-budgeted, and every drop goes through the same
omission store:

```jsonc
"_meta": {
  "omitted": {
    "refs": ["a1b2c3d4e5f6"],
    "tokens": 5840,
    "restore": "repowise expand <ref> (CLI) or get_symbol(\"repowise#<ref>\", query?) (MCP)"
  }
}
```

`get_symbol` resolves omission refs as well as symbol ids, and its optional
`query` searches within the stored content. See [MCP_TOOLS.md](MCP_TOOLS.md).

MCP calls also record their saving (the raw file exploration the answer
replaced) as `mcp:<tool>` rows in the same ledger. `_meta.tokens_saved` and
`_meta.replaced_tokens` appear on a response only with
`REPOWISE_MCP_DEBUG_META=1` (and on `get_overview`).

---

## The omission store

`.repowise/omissions/omissions.db` is a SQLite file kept apart from `wiki.db`,
so hook-time writes never contend with indexing. Outside a repowise repo it
falls back to `~/.repowise/omissions/`.

- One 12-hex ref serves the CLI, the hook and MCP.
- It is durable across sessions, so an agent resuming tomorrow can still
  expand yesterday's markers.
- It is pruned on write by age and size (7 days and 50 MB by default). The
  most recent row is never evicted, so a marker just printed cannot dangle.

---

## `repowise saved`: the savings report

```bash
repowise saved                  # per-operation rollup, totals, estimated dollars
repowise saved --by surface     # distill vs hooks vs MCP
repowise saved --by agent       # which agent the savings went to
repowise saved --by day         # daily rollup
repowise saved --since 2026-06-01
repowise saved --missed                  # savings raw commands left on the table
repowise saved --missed --missed-days 30
```

One ledger covers the distill command and hook, the hooks that replace a tool
result, and MCP calls. Savings are priced at the input rate captured when each
event was recorded, from the same pricing table `repowise costs` uses, and
events without a rate are reported as unpriced. Token counts are chars/4
estimates.

**Measured** savings compare a known before and after. **Inferred** savings
estimate the exploration an answer replaced. The command prints the split and
calls the total "estimated" whenever any of it is inferred.

### Missed savings: `repowise saved --missed`

`--missed` scans your local Claude Code transcripts for Bash/PowerShell calls
in this repo that did not go through `repowise distill`, and estimates what a
filter would have saved, using each filter's conservative CI floor. The default
window is 7 days (`--missed-days N` for more). Plain `repowise saved` adds a
one-line summary when there is something to report.

The scan is read-only and local (`~/.claude/projects/...`), and nothing is
uploaded. Codex transcripts are not scanned.

The local dashboard's Costs page leads with a savings card that combines the
distill ledger with MCP tool savings, priced at the input rate of the model
your coding agent ran.

---

## `repowise corrections`: recurring command fumbles

The same transcript reader finds commands the agent got wrong and then fixed:
a base command that failed and a later variant that succeeded. It classifies
each fumble and aggregates recurring rules:

```bash
repowise corrections                # report only (default window: 30 days)
repowise corrections --days 60
repowise corrections --write        # maintain the managed guidance block
```

| Kind | Example rule |
|---|---|
| wrong tool | use `.venv\Scripts\python.exe` instead of bare `python` |
| wrong path | `pytest`: use `tests/unit/cli/`, not `../../tests/unit/cli/` |
| unknown flag | `pytest` does not support `--looponfail` |
| missing arg | `tool` needs `--required-thing` |

A rule forms only when the error text names the dropped flag or path, so a
red-green test loop never becomes a "correction".

`--write` maintains a **"Known command corrections"** block between
`REPOWISE_CORRECTIONS` markers in the repo's `.claude/CLAUDE.md` (and
`AGENTS.md` when one exists): the most frequent rules first, at least 2
occurrences each, at most 10. When no rule clears the threshold the block is
removed. Content outside the markers is never touched.

---

## Measured savings

On a public OSS repository (microdot), one run per command, tokens estimated as
chars/4:

| Command | Raw tokens | Distilled | Saved |
|---|---:|---:|---:|
| `pytest -q` (11 failures) | 3,374 | 1,317 | **61%**, all 11 `FAILED` lines kept |
| `git log -50` | 3,064 | 331 | **89%** |
| `git diff` (30 commits of history) | 62,833 | 8,635 | **86%** |
| `git log --oneline -30` | 321 | 321 | 0%, already compact, passed through |
| `git status` (clean tree) | 83 | 83 | 0%, too small to distill, passed through |

The 0% rows are the net-positive guard. In an agent spot-check on the same repo
(a seeded 11-failure bug), the agent found the root-cause line and fix from the
distilled test output, the same conclusion as the raw-output run.

Fixture-suite medians across the core filters: at least 60% reduction on
test, build and lint output with zero error-line loss (asserted in CI).

Install and infra-plan logs compress harder because they are mostly
boilerplate. Measured on real captures, one run each:

| Command | Saved |
|---|---:|
| `npm ci` (1,344 packages) | **99.5%** |
| `pip install` (everything already satisfied) | collapses to `install: ok (no changes)` |
| `terraform plan` | **80.2%** |

Each still round-trips through `repowise expand`, and the error line in a
failing install survives verbatim.

---

## Configuration

The `distill:` block in `.repowise/config.yaml`:

```yaml
distill:
  enabled: true                  # master switch for this repo
  commands:
    enabled: true                # the command path (CLI + hook rewrites)
    permission: ask              # ask | off; unset follows your Claude Code rules
    families:                    # per-filter overrides: ask | allow | off | deny
      test_output: ask           # prompt on every rewritten test run
      git_diff: deny             # never rewrite git diff here
    disabled_filters: []         # filters to skip entirely, e.g. [logs]
  omission_store:
    ttl_days: 7                  # prune stored omissions after this
    max_mb: 50                   # size cap, oldest pruned first
```

With no block present, these defaults apply. `repowise doctor` validates the
block and reports the store size against its cap and whether the rewrite hook
is installed. Full key reference:
[CONFIG.md](../reference/CONFIG.md#the-distill-block).

---

## Safety model, in one place

| Risk | Mitigation |
|---|---|
| A filter eats a critical line | errors-first invariant, fixture tests, `expand` recovery, fallback to raw |
| Silent permission escalation | a rewrite is always `repowise distill <one recognized command>`. It follows your Claude Code rules for the command as written, and with no rule only an all-read-only command runs without a prompt. A repo's config can only make it stricter. Under Codex and Cursor only rewrites resolving to `allow` fire |
| Marker with nothing behind it | content is stored before the marker prints, and a store failure prints raw output |
| Compound-command semantics | substitution and file redirects are never rewritten. A chain or pipeline (macOS/Linux only) runs verbatim as one quoted token in distill's shell |
| Unindexed or stale repo | filters work without an index, and the index only improves ranking |
| Store growth | age and size caps, pruned on write, and `repowise doctor` reports size |

---

## See also

- [CLI_REFERENCE.md](../reference/CLI_REFERENCE.md#repowise-distill-command): `distill`, `expand`, `saved`, `hook rewrite`
- [MCP_TOOLS.md](MCP_TOOLS.md): `_meta.omitted`, the skeleton include, `get_symbol` refs
- [CONFIG.md](../reference/CONFIG.md#the-distill-block): the `distill:` block
- [HOOKS.md](HOOKS.md): every agent hook, including the read surfaces
