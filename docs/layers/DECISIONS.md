# Architectural Decisions

Use this page to record why your code is shaped the way it is, and to make sure
agents are told before they break it. Repowise keeps the choices behind your
code next to the code they govern. A coding agent records a decision when it
makes one, the decision comes into
force when that work merges, and from then on an agent editing those files is
told about it in one line. People audit and never review a backlog: they pin
the decisions that are law, veto the ones that are wrong, and ask their agent
to edit the rest.

Repowise also reads the reasoning your team already wrote down (ADR files,
`# WHY:` comments, commit messages, pull request bodies). Those mined records
are background. `get_why` serves them when asked, and an agent's discovery pass
puts the real ones in force.

Delivery to agents is a local lookup with no network. Recording and reading
decisions needs no LLM key. Only mining commits, pull request bodies and
comments calls a model.

## Quick start

```bash
repowise init                        # index; mines history once as background
repowise decision discover           # a prompt for your agent: check the background
                                     # records with the best evidence, keep the real ones
repowise decision status             # what is in force, what came in this week
repowise decision pin a1b2c3d4       # hold one as law
repowise decision config mode read-only   # or off, or full (the default)
```

Agents record their own decisions; see
[How decisions are recorded](#how-decisions-are-recorded). The dashboard's
**Decisions** page of a repository is a digest: what is in force, what came in
recently, the background, and history.

## Reading the results

### What a decision record is

| | What it is | Reaches agents unasked? |
|---|---|---|
| **Decision in force** | A choice someone stands behind: an agent recorded it and its commit merged, a person or agent accepted it with evidence, or a committed ADR says it is accepted | Yes |
| **Pinned decision** | A decision in force that a person holds as law | Yes, and listed by name in `CLAUDE.md` / `AGENTS.md` |
| **Background record** | Mined from history and not yet put in force. Stored with status `proposed` | No. `get_why` serves it when asked, labelled |

A record carries a title, the decision, context, rationale, rejected
alternatives, consequences, tags, the files or modules it governs (its scope),
its source, a confidence, a staleness score, and one or more evidence rows
(file and line, or commit, plus the quote).

Being in force is a recorded event in an append-only log, not a status flag.
Each entry carries a reason, a scope, an evidence reference and who signed it,
and Repowise refuses one that is missing any of those or the decision text:

```
$ repowise decision confirm 4b6ddc58
Cannot accept 4b6ddc58: no scope: name the files or modules it governs
Supply the missing parts with --decision, --reason, --scope or --evidence.

$ repowise decision confirm 4b6ddc58 --scope src/ingestion
Decision 4b6ddc58 accepted (governing)
```

Every lifecycle action adds a row, so the history of who granted and withdrew
authority survives.

### How decisions are recorded

#### By the agent, at commit time

The agent that made a choice is the one that knows why. It records it in one
call and cites the commit:

```bash
repowise decision add --agent claude_code --decision D --rationale R \
  --affects PATH --evidence-commit SHA
```

The record comes into force when that commit lands on the default branch,
whether by merge, squash or rebase. A commit reverted on the default branch
grants nothing. After a commit whose message states a choice, a hook asks the
agent once a session to record it (`capture_prompt`, on in `full`). A session
that never commits can be asked as it stops instead, with `repowise config set
decisions.stop_prompt true` (off by default, up to three times a session).

| Flag | Meaning |
|------|---------|
| `--decision` | The choice. With `--agent`, its opening words are the title unless `--title` is given |
| `--context`, `--rationale` | Why it was needed, why this choice |
| `--alternative`, `--consequence` | A rejected alternative; a tradeoff accepted. Repeatable |
| `--affects`, `--tag` | A file or module it governs; a tag. Repeatable |
| `--evidence-commit` | A commit the decision was made in. Repeatable |
| `--kind` | `architectural` (default) or `agreement` |
| `--agent`, `--session` | Sign as this coding agent, with its session id |
| `--format json` | Machine-readable output with the full id |

Adding a title that already exists updates that record, keeping any field the
new call leaves out. The JSON output reports `existed` and the `kept` fields.

`--kind agreement` records a rule about how the work is done ("never push
without review"). It is stored, not delivered, because those rules belong in
`CLAUDE.md` or `AGENTS.md`. `repowise decision discover --agreements` prints a
prompt that moves them there.

#### In the pull request description

On repowise.dev, the review bot also reads a short decisions block an agent
writes into the pull request description. Each entry is saved with the pull
request, shown in the bot's comment, and comes into force when the pull
request merges; closing it unmerged drops them. The block is optional, and the
local layer never needs it.

````markdown
<!-- repowise:decisions -->
### Decisions
- Retries live in the HTTP client, not in callers. Why: callers set different
  timeouts and three of them forgot to retry. Files: app/client.py, app/jobs/
<!-- /repowise:decisions -->
````

- Keep the two marker lines exactly as shown; only the first block is read.
- One `- ` bullet per decision with the decision, then `Why:` and the reason,
  then `Files:` and the paths. Indented lines continue the bullet.
- The decision's first sentence is its title (under 80 characters). The
  reason runs 15 to 1,000 characters.
- `Files:` takes 1 to 10 repository-relative paths, comma-separated. A folder
  ends in `/`. No globs or absolute paths.
- At most five entries. Editing the description before merge replaces them.

#### By a person

```bash
repowise decision add                                        # guided prompts
repowise decision add --title T --decision D [--affects PATH ...]   # no prompts
```

Guided prompts put the decision in force, signed by you. Flags store it as
background until someone confirms it (`repowise decision confirm ID`).

#### From history

| Source | Key | Reads | Needs an LLM key | On by default |
|--------|-----|-------|------------------|---------------|
| ADR files | `adr` | `adr/`, `adrs/`, `docs/adr/`, `docs/adrs/`, `docs/decisions/`, `decisions/`, `decision-records/`, `architecture/`, `doc/adr/`, the folder an adr-tools `.adr-dir` file names, and numbered files one subfolder down (`adr/v4/`). Up to 60 files, newest first; README, index and template pages are skipped. Nygard and MADR headings (numbered, decorated or translated like `背景（Context）`), `Status:`-style lines under the title, YAML frontmatter; a numbered ADR with no Decision heading reads the prose under its title as the decision | No (a model stage is optional) | Yes |
| Inline markers | `inline_marker` | `WHY:`, `DECISION:`, `TRADEOFF:`, `ADR:`, `RATIONALE:`, `REJECTED:` in any comment syntax. Uppercase only, like `TODO:` | No (a model stage is optional) | Yes |
| Commits | `git_archaeology` | Commit messages that carry a decision verb (migrate, switch to, replace, adopt, deprecate, drop, ...) | Yes | Yes |
| Pull request bodies | `pr` | Squash-merge and PR commit bodies that read like a PR description | Yes | Yes |
| Code comments | `comment` | Rationale prose in comments on the most central files | Yes | Yes |
| Agent sessions | `session` | Your local coding-agent transcripts | No for the gates; the structuring step uses a model when one is configured | No |
| Session discovery | `session_discovery` | One broad model pass over new transcript prose per update | Yes | No |
| Conventions | `conventions` | Import edges: a wrapper most files reach a library through | No | No |
| Manual entry | `cli` | `repowise decision add`, the dashboard form | No | Always |
| Agent entry | `agent` | `repowise decision add --agent <slug>` | No | Always |

`repowise init` mines the history window once. `repowise update` re-reads added
or modified ADRs and inline markers on changed files. Every `init` and `update`
checks each ADR record against its file at HEAD. A renamed ADR keeps its record,
which points at the new path. A deleted ADR's record is deprecated, out of
force and out of the review queue, and `get_why` shows it as background
labelled with the commit and date that removed the file. If the file comes
back, so does the record. `update` makes no model call for decisions unless
`decision config update-mining --on`. A committed ADR whose status says
`accepted` or `approved` and that names what it governs is in force on its own,
with the file recorded as the signer. The same decision found by two sources
becomes one record with two evidence rows.

An ADR governs the code files its Decision section names: a backticked or
linked path, or a backticked identifier that exactly one production file
defines (`SessionStore.save()` binds the file that defines `save` in
`SessionStore`). Its Context, its rejected or considered options, and a
sentence that rules something out ("never fall back to `legacyFallback()`")
bind nothing, and at most 20 files bind. An ADR whose decision names no such file is scoped by the
folders its text names.

`repowise decision discover` turns the background into decisions. It prints a
prompt that hands your agent at most 10 background records on production files,
each with its decision sentence, to check against the code, put in force with
evidence, or dismiss. Records with the most evidence come first (a stated
rationale, independent commits, more sources, the strongest source), then those
on the busiest files, with at most 2 from one directory while others wait. The
prompt tells the agent that most records fail the test and that it edits no
code in this run. If fewer than 5 decisions are then in force, the agent goes
on to record up to 5 rules the busiest ungoverned files clearly follow, each
backed by a commit and a verbatim quote, and none if it finds none. With no
background records, it does only that. It ends with a table of what it did, and
you review it on the Decisions page under This week. The dashboard copies the
same text.

### Lifecycle

An accepted decision has a currency, derived from the code on every read:

| Currency | Meaning | In force? |
|----------|---------|-----------|
| `active` | Still describes the code | Yes |
| `needs_review` | At least half of the files it names changed since it was recorded or last accepted, or what its rule rests on is gone, or two or more of the paths, names and literals it states are in no code file at HEAD | Yes |
| `uncheckable` | Names no file or module, so it cannot be checked against the code | Not delivered at edit time |
| `stale` | Every file it names is gone at HEAD (renames followed) | No |
| `superseded` | Replaced by a later decision someone named | No |
| `dismissed` | Withdrawn; kept for history | No |

- Staleness score: the fraction of a decision's governed files committed to
  since it was recorded, between 0 and 1. A reaffirm, accept or merge restarts
  it, so settling a decision clears `needs_review` at once.
- Sticky review: a dismissed record is kept as a tombstone, so re-indexing
  never proposes it again.
- Background retention: every `init` and `update` retires mined background
  records (from PR bodies, commits, code comments and sessions) that say
  nothing past their title: no decision text, or a decision that only
  repeats the title (a commit subject prefix aside), with no rationale,
  context, consequences or alternatives. Such a record that restates another from the
  same commit folds into it, or is dismissed when that one is in force. It calls no
  model, and never touches a record in force, pinned, reviewed, flagged as a
  bundle, or written by a person or an agent. Retired records are tombstones
  signed `repowise (rule)` with the reason:
  `repowise decision candidates --state dismissed --format json` lists them.
- Supersession: `repowise decision deprecate ID --superseded-by ID2` records
  the successor. Lineage comes only from that and from commit reversals.
  Repowise does not infer it from text similarity
  ([why](../architecture/decisions.md#supersession-and-conflict-detection)).

## Tuning

### One switch

`decisions.mode` turns the whole layer up or down. Set it with
`repowise decision config mode <off|read-only|full>`.

| Mode | Agents see decisions | Decisions are recorded |
|------|----------------------|------------------------|
| `full` (default) | Yes | Yes |
| `read-only` | Yes: what the repository already holds | No: no mining, no prompt to record, no agent putting one in force, nothing sent anywhere |
| `off` | No: every hook, MCP tool and the generated agent file stay silent | No |

Each mode sets the defaults of the finer switches (capture prompt, agent
acceptance, sync and the rest). One you set afterwards wins, except under
`off`. Details: [CONFIG.md](../reference/CONFIG.md#mode).

### People: pin, veto, edit

| Power | How |
|-------|-----|
| Pin | `repowise decision pin ID` holds a decision as law. It is listed by name in the generated agent file, and an agent that tries to retire it is refused and told to ask a person. `decision unpin ID` releases it, and it stays in force |
| Veto | `repowise decision dismiss ID` or `deprecate ID --reason R` withdraws a decision. A pinned one needs `--force`, which only a person may pass |
| Edit | Ask your agent. The dashboard's per-decision prompts cover review, pin, unpin, veto and edit |
| Approve | Optional. `repowise decision config approval --on` makes every new decision wait for a person (`decision confirm`), even after its commit lands |

Each signature records who signed and the kind of signer: `person`, `agent`,
or `import` (the committed manifest or an ADR). The person defaults to
`git config user.name`, and `--as` records a different identity. Agents sign as
themselves (`--agent claude_code --session "$SESSION_ID"`); the dashboard
badges any decision a person did not sign, and a generated `CLAUDE.md` line
marks it `[accepted by SLUG, not a person]`.
`repowise decision config agent-acceptance --off` keeps granting to people: an
agent's decision then waits for `decision confirm` even after its commit lands.

`repowise decision status` is the digest for a person: counts in force (split
into active, needs review and uncheckable, the same count the MCP server and
`get_why` quote) and pinned, the decisions that came into force in the last seven days with who
signed and the commit that landed them, and what capture did.

### Sharing decisions

#### The tracked manifest

`repowise decision export` writes the decisions in force to
`.repowise/decisions.yaml`, a file you commit, and `repowise decision import`
reads it back. On `import`, an entry whose store copy changed since the export
is skipped and listed, and `import --force` overrides the check. Once the file
exists, `repowise update` keeps it current. `update` never creates it, and
leaves it alone when it holds a committed edit the index has not read, with one
line saying `decision import` reconciles it. Format and merge rules: [architecture/decisions.md](../architecture/decisions.md#tracked-manifest).

#### Sync with repowise.dev

For a repository also on repowise.dev, `repowise decision config sync --on`
keeps the two in step on every `update`. `decision push` sends the decisions
recorded here, and `decision pull` brings down the ones in force there, such as
one the review bot learned from a pull request. Sync is off by default, needs
`repowise login` and a GitHub `origin`, and in `read-only` mode only pulls.

#### Capture policy

`decision config preset` picks which sources `init` mines,
`decision source set SRC --off` (or `--no-llm` to keep a source's parse and
skip its model stage) switches one source, and `decision llm --off` stops
every decision model call. `decision config show` prints the resolved policy,
with reasons.

| Preset | What it mines |
|--------|---------------|
| `default` | What a config with no `decisions:` block gets: ADR, markers, commits, PR bodies, comments, with the model on |
| `off` | Nothing from history. Agents and people still record |
| `local_only` | ADR, markers and sessions, deterministic only. No model calls |
| `balanced` | `default` minus comments, plus sessions and session discovery |
| `full` | Every source, model on |

Switching a source off stops new mining. It deletes nothing, and decisions in
force keep governing. With no provider configured, model stages report
`skipped`, never `failed`. Full block reference:
[CONFIG.md](../reference/CONFIG.md#the-decisions-block).

## Accuracy and limits

- Every stored field is checked against the verbatim source span. A field that
  is not grounded is cleared, and a record with no grounded field is rejected.
- Confidence is capped at 0.99 and rises with source authority and independent
  corroboration. It ranks; it is not a probability.
- The `session` source ships off: of 139 records it produced here, none had a
  context ([measurement](../architecture/decisions.md#session-mining)).
- Staleness measures whether governed files changed, not whether the decision
  is still true. `needs_review` asks an agent to settle it.

## Where it shows up

Agents get decisions at the moment they matter, with near-zero fixed cost per session (details in
[HOOKS.md](../agent/HOOKS.md)):

| Where | What the agent gets |
|-------|---------------------|
| Editing a governed file | One line per decision in force (up to three per file, each once a session, at most six a session), ending in its short id and `needs review` when its code has moved |
| After a commit | The capture prompt when the message states a choice; with `upkeep_prompt` on, the decisions the commit's files are under and the one command to settle each (still holds, replaced, knowingly broken) |
| `CLAUDE.md` / `AGENTS.md` | One pointer line to `get_why` when any decision is in force, plus the pinned decisions by name. While none is in force (mode `full`), one line instead: once setup is finished, offer the user a `repowise decision discover` pass, once. A no runs `repowise next --dismiss decisions`, which drops the line |
| Stopping | Nothing, unless `decisions.stop_prompt` is on: then, after real work with no decision recorded since, a request to record one or reply that there is none (up to three a session) |
| Session start | Nothing, unless `decisions.session_start` is on |
| `get_context`, `get_risk`, `get_change_risk` | A one-line pointer to `get_why` when a decision governs a named file; `get_risk` flags stale or contradicted governance |
| `get_answer` | Decisions in force that answer a why-question, cited in the answer |

`get_why` picks its mode from the call shape:

| Call | Returns |
|------|---------|
| `get_why()` | Governance health: counts, stale decisions, ungoverned hotspots |
| `get_why(targets=["src/auth/jwt.py"])` | The decisions in force over the path first, then at most two labelled background records. `include=["history"]` adds superseded and withdrawn decisions, the origin story from git, alignment, archaeology and episodes |
| `get_why(query="why is caching split?", targets=[...])` | Ranked decision search, optionally anchored to paths |
| `get_why(query=..., repo="all")` | The same search across every workspace repo |

When no decision covers a path, `get_why` answers with its rules lane empty;
`include=["history"]` adds the git history for that file and any rationale
comment in the source. With `mode: off` it answers
only that decisions are off. Full parameters:
[MCP_TOOLS.md](../agent/MCP_TOOLS.md#get_why).

`repowise decision list` and `show` report how often each decision reached an
agent and when last. When an [issue source](../reference/PLUGINS_REFERENCE.md#writing-an-issue-source)
has linked one of a decision's evidence commits to a tracker issue, `get_why`,
`repowise decision show` and the decision page list that issue. It never
changes whether a decision is in force or how it ranks. Code health reports `ungoverned_hotspot`,
`stale_governance` and `contradictory_decision` findings
([CODE_HEALTH.md](CODE_HEALTH.md)).

In the dashboard, the **Decisions** page of a repository is the digest described in
[Quick start](#quick-start).

## Reference

Every subcommand takes an optional trailing `PATH`, `--format json`, and
accepts an 8-character id prefix. Lifecycle commands exit non-zero on an
unknown id.

| Command | What it does |
|---------|--------------|
| `decision add` | Record a decision (see [How decisions are recorded](#how-decisions-are-recorded)) |
| `decision list` | Table of records with delivery counts. `--status`, `--source`, `--proposed`, `--stale-only` |
| `decision show ID` | Full record with evidence, signature, pin and deliveries |
| `decision candidates` | The background records, and why each was raised |
| `decision discover` | A prompt for your agent to put the real background records in force. `--agreements` moves working agreements into `CLAUDE.md` |
| `decision confirm ID...` | Put in force. `--reason`, `--scope`, `--evidence`, `--decision` fill gaps. `--preview` writes nothing |
| `decision reaffirm ID...` | Still holds: restarts its staleness clock |
| `decision pin ID...` / `unpin ID...` | Hold as law, or release |
| `decision dismiss ID...` | Withdraw and tombstone. `--force` for a pinned one (a person only) |
| `decision deprecate ID` | Retire, with `--superseded-by ID2` or `--reason`. `--force` for a pinned one (a person only) |
| `decision merge ID INTO_ID` | Fold a record into a decision in force. The old id keeps resolving |
| `decision dedupe` | Fold duplicate background records in one sweep. Dry run until `--apply` |
| `decision split ID` | Flag a record as bundling two choices |
| `decision export` / `import` | Round-trip `.repowise/decisions.yaml` |
| `decision push` / `pull` | Send to, and bring down from, this repo on repowise.dev. Needs `config sync --on`. `push --dry-run` needs nothing |
| `decision migrate` | Classify records from older stores. Dry run unless `--apply` |
| `decision health` | Counts, stale decisions, ungoverned hotspots |
| `decision status` | In force, pinned, the last seven days, and what capture did |
| `decision config show` / `mode` / `preset` / `discovery` / `agent-acceptance` / `approval` / `capture-prompt` / `upkeep-prompt` / `session-start` / `sync` / `update-mining` | The policy |
| `decision source list` / `set SRC --on/--off [--llm/--no-llm]` | Per-source switches |
| `decision llm --on/--off` | Master switch for model calls |

Full flags: [CLI_REFERENCE.md](../reference/CLI_REFERENCE.md#repowise-decision).

## See also

- [architecture/decisions.md](../architecture/decisions.md): source internals, evidence check, confidence, session mining, manifest rules, hook scoring.
- [INTELLIGENCE_LAYERS.md](INTELLIGENCE_LAYERS.md): where decisions sit among the layers.
- [CODE_HEALTH.md](CODE_HEALTH.md), [HOOKS.md](../agent/HOOKS.md), [CONFIG.md](../reference/CONFIG.md): governance findings, injection hooks, the `decisions:` block.
