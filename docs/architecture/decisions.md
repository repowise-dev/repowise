# Decisions: capture internals

How the decision layer captures, verifies and ranks records. For what a user
does with them, see [layers/DECISIONS.md](../layers/DECISIONS.md).

Code lives under `packages/core/src/repowise/core/analysis/decisions/` (sources,
policy, lifecycle, provenance), `packages/core/src/repowise/core/sessions/`
(transcript mining) and `packages/cli/src/repowise/cli/commands/augment_cmd/`
(hook delivery).

## Source registry

`policy.py` resolves `decisions.mode` first. `_MODE_DEFAULTS` is the one table
of the defaults each mode gives the finer switches (`agent_acceptance`,
`capture_prompt`, `require_approval`, `sync`, `session_start`,
`upkeep_prompt`, `stop_prompt`); a key stated in the config wins over its row, and
`to_config_block` writes only keys that differ from the mode's row. Derived
gates read the mode, not the stored keys: `captures` (mode `full` and
`enabled`) gates every machine source, update mining and landing acceptance
(which also waits while `agent_acceptance` is off or `require_approval` is on);
`delivers` (mode not `off`) gates every hook line, the MCP decision surfaces
and the generated agent-file block; `sends` (`sync` and `captures`) gates
`push`. Read surfaces call `policy_store.layer_mode(path)`, which reads an
unreadable config as `full`.

It also defines one `SourceSpec` per source: whether it has a deterministic
stage, whether it has a model stage, its authority (`machine` or `human`) and
whether it ships on. One resolved policy backs the CLI, the REST API and the
index pipeline, so `repowise decision config show` prints what the next `init`
or `update` will run.

| Key | Deterministic stage | Model stage | Default |
|-----|---------------------|-------------|---------|
| `inline_marker` | yes | yes | on |
| `git_archaeology` | no | yes | on |
| `adr` | yes | yes | on |
| `pr` | no | yes | on |
| `comment` | no | yes | on |
| `session` | yes | yes | off |
| `session_discovery` | no | yes | off |
| `conventions` | yes | no | off |
| `cli` | yes | no | always (not switchable) |
| `agent` | yes | no | always (not switchable) |

A source with no deterministic stage reports `skipped_no_provider` when no
model is configured; a hybrid source falls back to its deterministic stage. For
`session` that stage only stages candidates, which wait for a model before they
can become records.
A stored preset that enumerates its sources does not silently gain
`session_discovery` or `conventions`.

Source details:

- **ADR** (`adr.py`): files in a fixed set of ADR directories (`adr/`,
  `adrs/`, `docs/adr/`, `docs/adrs/`, `docs/decisions/`, `decisions/`,
  `decision-records/`, `architecture/`, `doc/adr/`), the folder an adr-tools
  `.adr-dir` file names, and numbered files one subfolder below either; up to 60, highest number first within a folder. README, index,
  overview and template pages are skipped. Nygard and MADR headings plus YAML
  frontmatter map to record fields; headings are read past numbering,
  decoration and bracketed translations, with a small map for Chinese section
  names, and `Status:`/`Decision:` lines under the title count as sections.
  An ADR with no Context or Decision section takes the prose under its title
  as the decision when it is numbered or declares a status and that prose is
  not a list of links. A status of `accepted` or `approved` maps to `active`.
  `adr_files.py` scopes the record to the production code files its Decision
  text names: backticked and linked paths (the doc-drift extractor and
  resolver), and `rule_check`'s cited identifiers inside code spans that
  resolve through the parsed symbols to exactly one production definition
  (`Owner.member` by its class or module). Rejected options and negated
  sentences are dropped first;
  the scope is capped at 20 files by `scope.bind_scope_files` and keeps the
  empty, binding scope basis. An ADR whose decision names no such file is
  scoped by the folders its text names. Self-acceptance happens in
  `persistence/crud/decision_ingest.py`: only `adr` is a tracked-artifact
  source, and only when git tracks the evidence file.
- **Inline markers** (`markers.py`): `WHY|DECISION|TRADEOFF|ADR|RATIONALE|REJECTED`
  followed by a colon, case-sensitive, after any comment leader. Up to 5
  continuation lines and 20 lines of context on each side. Fenced Markdown code is skipped.
- **Commits** (`commit_mining.py`, `commit_signals.py`): gated on decision
  verbs before any model call.
- **PR bodies**: only bodies with PR-description structure (`## Why`,
  `## Motivation`, `## Context`, `Closes #`, `Before:` / `After:`), up to 25.
- **Comments** (`rationale_comments.py`): block comments and docstrings on
  high-centrality files, bounded to 30 nodes, and only prose with a rationale
  cue ("because", "instead of", "trade-off", "we chose", "deliberately").
- **Conventions** (`conventions.py`): a wrapper of an I/O library that most
  files reach the library through while few import it directly. Go and Java
  are counted by package. Up to 10 per index.

### ADR records follow their file

Every `init` and `update` checks each ADR record against its file at HEAD. A
renamed ADR keeps its record, which points at the new path. A deleted ADR's
record is deprecated, out of force and out of the review queue, and `get_why`
shows it as background labelled with the commit and date that removed the file.
If the file comes back, so does the record. `update` re-reads added or modified
ADRs and the inline markers on changed files.

### The discover prompt

`repowise decision discover` hands the agent at most 10 background records on
production files, each with its decision sentence. Records with the most
evidence come first (a stated rationale, independent commits, more sources, the
strongest source), then those on the busiest files, with at most 2 from one
directory while others wait. The prompt says that most records fail the test
and that the run edits no code. If fewer than 5 decisions are in force
afterwards, the agent goes on to record up to 5 rules the busiest ungoverned
files clearly follow, each backed by a commit and a verbatim quote, and none if
it finds none. With no background records it does only that. It ends with a
table of what it did.

## Rationale comments without a record

When no record answers, `get_why` serves comments from the source as evidence,
never as a decision. A question naming no file reads the repository harvest
(`rationale_harvest.py`), refreshed per git blob into
`.repowise/rationale_harvest.json` on each index write. Marker mode takes up to
three comments per file that carry a causal cue; plain mode, used while no
decision is accepted, takes every production comment. A vendored or generated
file (`core.code_origin`, read with the repo root) serves neither mode: its
comments explain someone else's code.

## Evidence verification

Every produced field (`decision`, `rationale`, `source_quote`) is checked
against the verbatim source span the extractor recorded (`provenance.verify_quote`).

| Verdict | Fires when | Confidence multiplier |
|---------|-----------|-----------------------|
| `exact` | The normalized quote is a substring of the span | 1.0 |
| `fuzzy` | Token overlap with the span is at least 0.6 | 0.85 |
| `unverified` | Neither, or no span to check | 0.6 |

An ungrounded field is cleared. A candidate whose every produced field is
ungrounded is rejected. A candidate with no source text at all is kept but
stamped `unverified`.

## Confidence

`provenance.py` computes:

```
earned = 0.5 * (top_rank / 9) * (filled_fields / BODY_FIELDS)   # completeness scaling, when known
conf   = (0.4 + earned + min(0.12, 0.04 * (corroborating_sources - 1)))
         * verification multiplier
         * 0.85 if top_rank <= 2
clamped to [0, 0.99]
```

The rank ladder (`SOURCE_RANK`): `cli` 9, `session` 8, `agent` 8 (a coding
agent's own proposal), `adr` 7, `pr` 7,
`commit` / `git_archaeology` / `conventions` 6, `inline_marker` 4, `comment` 3.
Retired sources keep their rungs (`changelog` 5, `readme_mining` 3,
`code_comment` 2) so old rows still rank. `session` sits above `adr` because a
transcript carries what a person said while deciding; an ADR is a later
write-up. When two sources describe one decision, headline fields come from the
higher rank and the other is kept as a corroborating evidence row.

## Currency

`lifecycle.effective_currency` derives the shown currency from the stored one:
`superseded`, `dismissed` and an explicit `needs_review` are returned as set.
An `active` record becomes `uncheckable` with no scope, `stale` when every
named path is gone at HEAD (`head_artifacts.py`, renames followed, shallow
clones treated as present), `needs_review` at staleness 0.5 or above, and
`active` otherwise. Working agreements (`kind: agreement`) are repository-wide
and always read `active`. Only `active` and `needs_review` govern.

## Supersession and conflict detection

`evolution.detect_supersessions_and_conflicts` scopes candidate pairs by
embedding similarity, then looks for opposing verbs or reversal phrases, with a
model tiebreaker. It is disabled (`SEMANTIC_SUPERSESSION_ENABLED = False`):
among records from one repository, high cosine similarity is the baseline, not
evidence of a shared topic. It is the only writer of `supersedes` and
`conflicts_with` edges, so those edges are not inferred. Lineage comes from the
diff-driven pass on `update` (`reverts.py`), which marks a decision a commit
reversed, and from `deprecate --superseded-by`, which records the successor on
the record.

## Session mining

`sessions/miners/decisions.py` reads coding-agent transcripts through adapters
in `sessions/adapters/` (`claude_code`, `codex`). Only `claude_code` is read
unless `decisions.harnesses` names more. Codex stores sessions by date, so the
repository a line belongs to is decided by its recorded working directory;
sessions imported into Codex from another harness are skipped. Reading is
incremental from a cursor.

Three stages:

1. **Gates.** A user correction needs a pushback lead ("no,", "don't",
   "actually,", "instead"). An explicit choice needs a decision verb paired
   with a causal marker. A dead end needs three consecutive failures of the
   same command (`DEAD_END_FAILURES = 3`).
2. **Structuring.** One batched model call per update, capped at 60
   candidates (`MAX_STRUCTURED_PER_UPDATE`). Every field must quote the
   transcript; an ungrounded `source_quote` rejects the candidate.
3. **Promotion.** Seen in two distinct sessions, or one direct correction, the
   record is written as a `proposed` candidate with `source: session`. Repeat
   observations add evidence rows.

The `session` source ships off. In a measured run on the Repowise repository it produced 139
records, none with a context and 115 with neither context nor rationale.

Staging lives in `.repowise/sessions/sessions.db`. Transcript files are read
locally, and decision records keep only the distilled text. The model stages do
send text to the configured provider: structuring sends each candidate's clipped
quotes and file names, and [broad discovery](#broad-discovery) sends the newly
read prose. With `session.llm: false`, `decision llm --off` or no provider,
nothing from a transcript leaves the machine. The same switch gates
injected-decision feedback and update-time hook-efficacy replay.

### Broad discovery

`session_discovery` (`analysis/decisions/discovery/`) makes one model call per
update over newly read user and assistant prose, bounded by
`discovery.max_sessions` (1-24, default 12) and `discovery.max_input_tokens`
(2,000-60,000, default 30,000). It reuses the `session` source's read, so it
depends on that source being on. Each prose span carries an id; a candidate
must cite sent ids, quote near-verbatim, overlap the claim's content words,
and name only paths the cited turns' tools touched. Bundled claims are flagged
for splitting. Unsent prose stays queued oldest-first; a provider failure
requeues and retries on the next two updates.

## Tracked manifest

`repowise decision export` writes accepted decisions to
`.repowise/decisions.yaml`; `repowise decision import` reads them back:

```yaml
# Accepted architectural decisions for this repository.
version: 1
decisions:
- id: 228ddce7b28c4f93a8f1e8976dd1ba4c
  title: Avoid feature gating
  decision: Do not add feature gating.
  reason: Feature flags outlived their purpose here
  scope:
  - packages/core
  currency: active
  source: session
  accepted_at: '2026-09-01T13:04:22+00:00'
  base_token: a7b2f65a4d2b17f5
  accepted_by: Jane Doe
```

- The file is ordered by id with a fixed field order, so a one-line change is
  a one-line diff.
- Each exported entry also carries `base_token`, a 16-character SHA-256 prefix
  over its accepted title, decision, stripped reason, sorted scope, stored
  currency and kind. It excludes store-local acceptance ids, timestamps and
  provenance, so equivalent content has the same token across clones. Keep
  the token when editing an entry; the next export refreshes it.
- `export` un-ignores this one file if a `.repowise/` rule in `.gitignore`
  hides it.
- On `import`, new entries are created and accepted with the file as accepter
  (signer kind `import`). An edited entry is re-accepted when its base token
  matches the store; differing content with a mismatched token is skipped as
  "changed in the store since this file was exported". Matching content stays
  unchanged, and older entries without a token keep the previous behaviour.
  `decision import --force` overrides only the token check; missing reasons
  or scopes, alias clashes, folded duplicates and superseded wording still skip.
- Records the file does not hold are left alone on `import`, since a missing
  line may be a bad merge.
- An empty store never overwrites a non-empty committed file, and a file
  written by a newer Repowise is refused.
- Candidates and episodes stay out of the file.

## Review state and lanes

Background records carry a review row (`open`, `accepted`, `merged`, `needs_split`,
`dismissed`) with the source that raised it, extractor version, bundling flag, whether
any scope is named, and a priority equal to the acceptance check's verdict at
the last index. Re-extraction refreshes signals but never review state.
The dashboard sections (In force, Recent, Background, History) are a join onto
the acceptance log, not a filter on status, so `GET /api/repos/{id}/decisions?lane=...` and `/decisions/lane-counts`
differ from `/decisions/counts`.

`decision status` keeps no run log: it derives its figures from records,
review rows, staging queues and `decision_extraction` cost rows, so spend is
all-time and a queue a store predates is reported absent.

## Background retention

`persistence/decision_retention.apply_retention` is the last pass of
`apply_decision_lifecycle`, so it runs after the decision upsert on `init` and
on a full `update`, in a savepoint, with no model call. It acts only on
`proposed` records from `pr`, `commit`, `git_archaeology`, `comment` and
`session` that are not accepted, have an `open` review row, are not flagged
`needs_split`, are not held for an agent, hold no evidence from any other
source, and that no `superseded_by` link or graph edge points at.

- Restatements: the write path's `RewordingIndex` (same lane, shared commit,
  same decision text or title) runs over the store in keeper order, for
  records the rule below would retire; such a record is never a keeper. A match
  against another eligible record folds through `apply_dedupe`; a match
  against a record in force, retired or reviewed dismisses the restatement,
  since folding would change that record. A shared commit alone is not a
  match: one PR body states several decisions.
- Empty records: dismissed when the body holds nothing past the title
  (`record_completeness` counts the decision field alone) and the decision is
  blank, or one line holding no word, number or negation the title lacks,
  after any conventional-commit prefix (`perf(scope): `).

Dismissals are signed `repowise`, kind `rule`, with the reason on the review
row, and are the tombstone re-extraction honours. A record this pass retired
keeps no restatement out, so a fuller re-mine of the same claim is not
dismissed for restating it.

## Coming into force on merge

`merge_accept.accept_landed_decisions` runs on `update`. For each record an
agent recorded with evidence commits and no acceptance yet, it asks git
whether those commits reached the default branch (`landing.py`: an ancestor
of it, or a squash or rebased copy matched by subject and changed files) and
were not reverted there since, then signs the
acceptance as that agent with the landing commit as evidence. It grants
nothing with `require_approval` on or outside mode `full`; the records wait.

## Hook delivery

`augment_cmd/decision_inject.py`:

- Edit time: a decision in force governs the files its scope names and every
  file under a directory it names, read through `decision_node_links` (file
  and directory links only; derived module links do not govern). Up to
  `_MAX_EDIT_DECISIONS_PER_FILE = 3` per file, each once a session, and
  `_MAX_EDIT_NOTICES = 6` a session.
- Session start (off unless `decisions.session_start`): scores records against
  the session's likely working set (dirty and staged files, branch changes,
  the previous session's edits, branch-name tokens) expanded one hop through
  imports and co-change partners, multiplies relevance by confidence and
  freshness, and injects under `_TOKEN_CAP = 400`, with labelled background
  records in a separate section under `_CANDIDATE_TOKEN_CAP = 103`.

`augment_cmd/decision_capture.py` fires on a fresh `git commit` in the shell:
the capture prompt (two or more decision signals in the message, once a
session, never for a commit a record already cites) and, with
`upkeep_prompt`, the decisions in force over the commit's files (at most
three, each once a session).

`cli/decision_stop_hook.py` answers the Stop event when `stop_prompt` is on
(`repowise-augment --decision-stop`, routed before the augment package
imports). Stop fires at every turn end, so it asks by work, as
`hookSpecificOutput.additionalContext` rather than a block: never with
`stop_hook_active`, only when the transcript shows `MIN_TOOL_CALLS` tool
calls since the last mark (read on from the last stop's offset), each later
ask needing `SPACING` times the previous gap, at most `MAX_ASKS` a session, and
only when no `agent` or `cli` record was
created since the last mark (the transcript's first timestamp before the first
ask). A record moves the mark without asking. The mark lives in the shared
hook-session state; a ledger row per ask number (surface `capture`, category
`stop_prompt`) is the claim.

Every delivered line is recorded in the sessions sidecar
(`core/sessions/deliveries.py` counts them per decision for `decision list`
and `show`); with `hooks.measure` on, `update` reads the transcripts locally
to settle whether the agent acted on each. That verdict does not change
staleness.

## Generated agent files

`generation/editor_files/fetcher.py` gives `CLAUDE.md` and `AGENTS.md` one
pointer line to `get_why` when any decision is in force, plus up to five
pinned decisions by title (pinned first in the query window). While no
decision is in force, mode `full` writes one line asking the agent to offer
the user a `repowise decision discover` pass once setup is finished; the next
regeneration after the first decision comes into force drops it, and so does
a declined offer (`repowise next --dismiss decisions`, stored in
`action_states` under `decisions_seed` and read by
`setup_facts.decisions_seed_declined`). Mode `off`
drops the block; any mode but `full` drops the line that tells the agent how
to record a decision, and the offer.
