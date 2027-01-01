# Distill: index-aware output distillation

Use distill to stop your coding agent spending its context on output it never
needed: 300 lines of passing tests around 4 failures, a full `git log`, a
60k-token diff to review one hunk. Distill compresses that output before the
agent reads it. Errors come first, and everything dropped can be restored. It
needs no LLM key.

```bash
repowise distill pytest -x        # run pytest, print a compact errors-first rendering
repowise expand a1b2c3d4e5f6      # restore anything that was omitted
repowise saved                    # tokens and dollars saved so far
```

**Guarantees** (enforced by the engine and asserted by tests):

- **Failures keep their reason.** In test, build, lint, install and plan output,
  every line that reads as an error is shown: `error`, `failed`, `panic`, names
  such as `KeyError` or `NullPointerException`, and pytest's `E` lines. Test and
  build output also keeps where it happened (`file:line`, `--> file:line`) and the
  indented lines that explain it. Two limits: a failing `go test -v` test shows
  its first and last 10 lines and 20 error lines between them, and a log collapses
  repeats of one message to a count.
- **Other commands' lines survive.** A filter shortens only the lines it knows are
  its own command's. In a chain (`&&`, `;`, `||`, a new line) everything else is
  printed as it is, and when the parts cannot be told apart the output stays raw.
- **Reversible.** Raw output is stored before any marker is printed, and
  `repowise expand <ref>` returns it byte-for-byte.
- **Fallback to raw.** A filter error, a storage failure or a rendering that is
  not smaller prints the original output unchanged.
- **Net-positive only.** Output is distilled only when it gets smaller, marker
  included. Small outputs pass through untouched.
- **Exit codes preserved.** `repowise distill <cmd>` is a drop-in wrapper for
  scripts and agent tool calls.

Distill also works on a repo with no index. With one, it uses symbol bounds,
graph centrality and hotspots to choose better what to keep.

---

## The surfaces

### 1. `repowise distill <cmd>`: the executor

Runs the command (shell semantics preserved), captures stdout and stderr, picks
a filter by command shape and then by content, and prints the compact
rendering. Colour codes are removed first (`expand` still returns them). These
filters ship:

| Filter | Commands | What it keeps |
|---|---|---|
| `test_output` | pytest, jest, vitest, cargo test, go test | failures, assertion details, locations and the summary, with each failure capped on its own. Runs of passes collapse |
| `build_output` | npm/tsc/cargo/go builds | errors with the lines that explain them, warnings and locations, without progress and boilerplate |
| `lint_output` | eslint/biome, ruff/flake8/mypy, clippy, golangci-lint | errors verbatim, warnings grouped by rule id with counts and file:line anchors, fixable totals |
| `install_output` | pip, uv, poetry, npm/pnpm/yarn install, cargo install, brew, bundle, composer | what changed and the final summary. An all-satisfied run collapses to `install: ok (no changes)` |
| `infra_plan` | `terraform`/`tofu plan`, `helm diff`, `helm upgrade --dry-run` | the plan summary and the resources that change. A no-op collapses to `plan: no changes` |
| `git_status` | `git status` | porcelain-style compact status |
| `git_log` | `git log` | recent subjects, authors and counts. A log with `--stat`, `--name-only`, `--name-status`, `--graph` or its own `--format` is left alone |
| `git_diff` | `git diff`/`show`, `git log -p`, `gh pr diff` | every changed line and hunk header. Unchanged context, lockfiles and generated files fold to one line each. A very large diff keeps hunks for the most-changed files and lists the rest with counts (`--stat` output has its own `git_diff_stat` filter) |
| `search_results` | grep / rg floods | every match, grouped by file, up to 200. Above that, per-file counts with the first and last match |
| `file_listing` | ls / find | every name, grouped by directory, up to 200 entries. Above that, a sample per directory |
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
`get_symbol("repowise#<ref>")` (see [MCP](#6-mcp-response-budget-_metaomitted)).

### 3. The command-rewrite hook (Claude Code + Codex)

A PreToolUse hook rewrites noisy agent commands: `pytest -x` becomes
`repowise distill pytest -x`. Read-only commands such as `git status` run
without a prompt. Tests, builds and installs follow your own Claude Code rules
for the command as written (see [Permissions](#permissions)).

`repowise init` installs the Claude Code hook. An interactive run asks at its end
(default yes). A run with no terminal (an agent or CI) installs it only with `--yes` or
`--distill-hook`, since the hook is user-level. `--no-distill-hook` and
`--no-editor-setup` leave it off, and a repo that opted out stays off. The
Claude Code plugin ships the same hook. To manage it yourself:

```bash
repowise hook rewrite install
repowise hook rewrite status
repowise hook rewrite uninstall    # removes only the repowise entries
```

`uninstall` stops the rewrite in every repo and switches this repo off. Another
repo that said yes still shortens output [after the command
ran](#4-shortening-after-the-command-ran-claude-code) until you run
`repowise config set distill.commands.enabled false` there.

The hook covers both Claude Code shell tools, Bash and (on Windows) PowerShell.

**Codex.** `repowise agents add --target=codex` adds an entry to
`~/.codex/hooks.json`, which covers every repo. `repowise hook rewrite install`
adds it too when `~/.codex` exists. Run `/hooks` inside Codex to
trust it. Two limits come from Codex's hook protocol:

- Codex applies a PreToolUse rewrite only from **version 0.137**. On older
  builds the entry is skipped, and `repowise hook rewrite status` says what
  your build can do.
- Codex cannot show a rewritten command for approval, so only a rewrite that
  resolves to `allow` fires. Anything that would ask passes through unchanged.

`hook rewrite install` also maintains an "Output Distillation" section in the repo's
`AGENTS.md` that teaches the agent to run `repowise distill <cmd>` itself and
to `repowise expand` markers instead of re-running commands. This works on
every Codex version. `uninstall` removes the section and restores your
`AGENTS.md` byte-for-byte.

**Cursor.** `repowise agents add --target=cursor` adds a `preToolUse` entry
(matcher `Shell`) to `~/.cursor/hooks.json`, beside your own hooks.
`repowise hook rewrite install` adds it too when `~/.cursor` exists. As under
Codex, only a rewrite that resolves to `allow` fires.

#### What gets rewritten

- Read-only commands (git reads, searches, listings, logs, `tsc --noEmit`) are
  rewritten and run without a prompt.
- Tests, linters, builds, installs and `terraform plan` are rewritten and ask
  first, unless you allow the original command.
- Substitution, redirects to files, watch modes, PowerShell cmdlets and any
  shape the hook does not recognize are left alone.
- Chains and pipes are rewritten in Bash, Git Bash on Windows included, and not
  in PowerShell.

Full lists: [hooks reference](../reference/HOOKS_REFERENCE.md#what-the-rewrite-hook-changes).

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

An `allow` rule counts only for the tool it names, as in Claude Code: a command
from the PowerShell tool needs a `PowerShell(...)` rule. A `deny` or `ask` rule
for either tool counts for both. For Codex and Cursor the hook reads
`PowerShell(...)` allow rules on Windows and `Bash(...)` ones elsewhere.

A repo's `.repowise/config.yaml` arrives with every clone, so it can only make
things stricter ([Configuration](#configuration)). When the agent types
`repowise distill` itself, `repowise hook rewrite install --allow-rule` adds the
Bash and PowerShell rules that let those calls run without a prompt.

Declining the `repowise init` question turns rewriting off in that repo, even
when another repo installed the hook. A workspace `init` asks once for every
repo you selected, and `repowise hook rewrite install -w` turns them all back on.

`repowise init` also adds a short "Output Distillation" section to the managed
`CLAUDE.md`, so any agent can use distill with or without the hook.

### 4. Shortening after the command ran (Claude Code)

The rewrite hook leaves some commands alone. In `auto` mode, for example, every
test, build and path outside the repo runs as written. For those, a PostToolUse
hook shortens the output after the command ran.

- **The command is never changed.** It runs exactly as you or your permission
  mode approved it, so this works the same in every mode and asks nothing.
- **Same filters, same marker.** The output Claude would have seen is stored
  first, and `repowise expand <ref>` returns it.
- **Only stdout is shortened.** Stderr and every other field of the result stay.

It acts on one command that distill knows, with 4,000 characters of output or
more. These stay as they are:

| Output | Why |
|---|---|
| A command that failed | Claude Code gives hooks no way to replace a failed result |
| Over about 30,000 characters | Claude Code already shows a short preview and the path of the full file |
| Two or more commands that print (`git log && git status`) | One filter could drop what the other command said |
| Anything run through `repowise`, or already carrying a marker | It is not shortened twice |
| A `cat` or `tail` of a source file, images, background and interrupted commands | They are not noisy text output |

A failing test run is therefore shortened only by the rewrite hook or by
`repowise distill`. To have that in `auto` mode, allow the command (for example
`Bash(pytest:*)`).

It needs Claude Code 2.1.218 or newer, and older versions show the original
output. It is on in a repo where the `repowise init` question was answered yes,
which writes `distill.commands.enabled: true`. The switches in
[Configuration](#configuration) that turn rewriting, a family or a filter off
turn this off too.

### 5. Read intelligence: skeletons and stale-read notices

An agent can ask for a **file skeleton**: every signature, the imports, and the
bodies of only the most central symbols:

```
get_context(["src/big_module.py"], include=["skeleton"])
```

On Claude Code, hooks do the same on their own. They serve large files as
skeletons, collapse repeated reads of unchanged ranges, warn when an earlier
read is out of date, and can digest grep floods. See
[HOOKS.md](HOOKS.md#posttooluse-enrichment-on-tool-calls).

### 6. MCP response budget: `_meta.omitted`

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

| Command | Saved |
|---|---:|
| `npm ci` (1,344 packages) | **99.5%** |
| `git diff` (30 commits of history) | **86%** |
| `pytest -q` (6 failures, 1 error) | **41%**, with every exception and its location |

One run per command, with tokens estimated as characters divided by four. Output
that is already small passes through untouched. More commands: [How we measured](../BENCHMARKS_METHODS.md#method-distill).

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

## See also

- [CLI_REFERENCE.md](../reference/CLI_REFERENCE.md#repowise-distill-command): `distill`, `expand`, `saved`, `hook rewrite`
- [MCP_TOOLS.md](MCP_TOOLS.md): `_meta.omitted`, the skeleton include, `get_symbol` refs
- [CONFIG.md](../reference/CONFIG.md#the-distill-block): the `distill:` block
- [HOOKS.md](HOOKS.md): every agent hook, including the read surfaces
