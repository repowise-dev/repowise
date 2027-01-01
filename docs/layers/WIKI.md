# The Wiki

Use the wiki to read and search your codebase as documentation, and to
control how it is written. Repowise builds it at index time: a page per source
file, per selected public symbol, per subsystem, per infrastructure file
and per API surface, plus a repository overview and an
onboarding collection. It is refreshed incrementally on every commit, and it is
what `get_answer`, `search_codebase`, the CLI and the local dashboard read from.

Almost all of it is rendered from your code's structure with no model in the
loop. A provider key adds prose to the subsystem layer and the top-level
narrative pages. It does not switch the layer on: a repository indexed with no
key gets a complete wiki, not a placeholder.

## Quick start

```bash
repowise init                      # builds the wiki as part of indexing
repowise init --no-prose           # keyless and free, guaranteed no spend
repowise update                    # re-renders only what your commits touched
repowise generate                  # fill in the subsystem prose later
repowise restyle reference         # re-render every page in a different voice
repowise serve                     # browse it at localhost:3000
repowise export --format markdown  # write it out as files
```

### Adding prose later

Upgrading is in place and incremental. Neither command re-indexes. Only the
generation you asked for runs.

```bash
repowise generate                        # every subsystem page still unwritten
repowise generate --path src/api         # under a path prefix or glob
repowise generate --stale                # pages whose code changed since writing
repowise generate --all                  # rewrite the prose everywhere
repowise update --full                   # every stale page, or the whole wiki on a fast index
```

`generate` writes the model-written pages and only those. Naming a structural
page with `--page` is an error, because those pages refresh on
`repowise update` for free. Run bare on a terminal, it prints the wiki's state,
defaults to the unwritten pages, and ends at the normal cost confirmation.

## Reading the results

### What gets generated

Pages are produced in ordered levels, most local first, so a page that quotes
another is generated after it.

| Level | Page type | One per | Written by |
|-------|-----------|---------|------------|
| 0 | `api_contract` | API spec (OpenAPI, proto, GraphQL) or FastAPI / ASP.NET route module, with the method, full path and handler of each route it serves | structure |
| 1 | `symbol_spotlight` | selected public symbol | structure |
| 2 | `file_page` | eligible source file | structure |
| 4 | `module_page` | subsystem in the concept tree | model, structure when keyless |
| 5 | `flow_page` | operation walked end to end (3 to 6 per repo) | model, structure when keyless |
| 6 | `repo_overview` | repository | model, structure when keyless |
| 7 | `infra_page` | Dockerfile, Makefile, Terraform file or container entrypoint script | structure |
| 8 | `onboarding` | slot | model, structure when keyless |

The onboarding reading order is Project Overview (the repository overview),
Getting Started and How It Works. Active Landscape sits in the project activity
section and is rendered from git history with no model, keyed or not.

Getting Started is written from the top of the README, the user guides, the
contributor guide and the commands the repository states: Makefile and justfile
targets, tox environments, task tables in `pyproject.toml`, `package.json`
scripts, and the lines a pull request's GitHub or GitLab CI runs. Each command
is cited with the line that states it. Without a model the page lists the same
commands and quotes the same documents.

A flow page follows one operation, such as a command, a route or an agent tool,
from the function that starts it through the calls that carry it. Every step is
cited as `path:start-end` and says how it runs, such as in a loop or under a
condition. The steps come from the call graph, so they are the same with or
without a model. A model only explains them.

- Methods that could each answer a call are listed as alternatives of one step.
- A job or callback passed to another call is a step "handed over as a value",
  because whoever receives it decides when it runs.
- A step that queues a Celery task ends with the name of that job. The job runs
  separately in a worker, so it is not a step of its own.
- Pages start from the repository's known entries: its programs first, then HTTP
  routes, commands, agent tools, background jobs, message consumers and public
  API. A route whose function is not known is listed and gets no page. A
  repository with no known entry falls back to large functions nothing calls.
- The title is what a person types (`How app sync works`), the request it
  answers, or the first sentence of the function's docstring.

How It Works is told from the flow pages. Without a model it lists what each
operation does, where it starts and what it calls first, and `repowise update`
keeps that list current.

How It Works ends with "What starts this code": the entry points found in the
code by kind (programs, HTTP routes, CLI commands, agent tools, jobs, message
consumers, UI pages, public API), with the number of each. Up to ten are listed
by name. More are told by their eight largest areas (a route's first segment, a
command's group or verb, a class), each with its size and one example, those with
a walkthrough first. A name links to its walkthrough, or to its file when it has
none. No model writes this part. A kind with nothing found is left out, which
does not say that the repository has none.

The repository overview carries the system map, a tiered diagram of who uses
the system, the ways in, the server, the engine and the data store. Structure
picks its boxes and arrows, and a configured model only names them. The same
map is stored as data in the overview page's `metadata.system_map`, so a reader
of `GET /api/pages/{page_id}` gets the structure without parsing the diagram.

### Which pages exist

By default there is no page budget. Every page type below the concept tree is
rendered from structure and costs no tokens, so each bucket takes every
candidate that clears its eligibility floor.

`max_file_pages` bounds the file bucket, highest importance first, for very
large repositories. Unset lets a size policy decide, `0` means one page per
eligible file, and a positive value is a hard cap. It does not reduce model
spend, because file pages are rendered from structure either way. A keyed and a
keyless index of the same commit agree about which files have pages.

### What a model writes

Four page types are model-written when a provider is configured: `module_page`,
`flow_page`, `repo_overview` and `onboarding`. These pages explain how the codebase fits
together above the file level. Everything else is rendered from the parse, the
import graph and git history, and no model ever sees it.

A model-written page is prompted with assembled material, not raw source:
parsed structure and signatures, what the subject imports and what imports it,
ownership and churn signals, its significant commits, and the pages it should
link to. The result explains *why* instead of restating *what*.

What the model wrote on the overview and the onboarding pages is then held
against that material, with no second model call. A citation of lines the prompt
did not show, the name of a page that does not exist and an empty code block are
taken out, and the sentence around them stays. Text reused from an earlier run
is checked too.

#### Keyless runs

`repowise init` never requires a key. Without one it renders the whole wiki from
structure and exits 0. Ask for it explicitly with `--no-prose`, which is what
free-tier, CI and [air-gapped runs](../start/OFFLINE.md) want.

A keyless run builds every page from structure. What the repository does is not
in its structure, so the overview quotes the README's introduction, with the
lines it comes from, or the root manifest's description when the README has
none. A model adds the subsystem prose, written answers from `get_answer` (keyless, it returns ranked, cited
evidence), and decisions read from pull requests, history and comments.
Decisions from inline markers and ADR files are mined either way. Semantic
search comes from an embedder, which is separate from the model and runs
locally with Ollama (`ollama pull embeddinggemma`, then
`repowise reindex --embedder ollama`). Full-text and symbol search, file and
symbol pages, hotspots, ownership, dead code, the dependency graph and code
health are identical.

### What `update` re-renders

`repowise update` does not rebuild the wiki. It finds the files changed since
the last sync, walks the dependency graph for the pages those changes affect,
and re-renders only those, typically a handful per commit.

In a wiki built from code, the pages about many files (modules, the overview,
onboarding) catch up once a week: the update that re-scores health for every file
also renders the whole wiki. A wiki with pages a model wrote is left as it is.

A model-written page whose prompt and model are unchanged is reused verbatim,
with no tokens spent. A structure-rendered page re-renders when its subject or
the renderer (template, style, output language) changes, so a Repowise release
that edits a template re-renders every page of that type once. That is
intended, not drift.

API-contract and infra pages follow the rebuilt graph on every update,
and a page selection drops is removed. A deleted file's page stays as a
tombstone for 30 days, and a renamed file's as a redirect. Page counts and
freshness shares leave tombstones out.

`--cascade-budget N` caps how many pages a single update may regenerate from
cascading changes. Unset, it is adaptive in a wiki a model writes, which is what
you want except on a very large refactor commit. A wiki built from code normally
needs no cap: only pages whose text can move are rendered. The pages it leaves stale are listed in the warning;
`repowise update --full` refreshes all of them.

Pages also carry a freshness status of `fresh`, `stale`, `expired` or `unknown`.
Expiry by age takes priority, then a source-hash mismatch marks a page stale.

## Tuning

### Styles

A **style** controls the voice and density of the prose without changing the
structural markdown. Headings and sections stay the same, so search, the table
of contents and cross-links keep working across a style change.

| Style | Best for | What it reads like |
|-------|----------|--------------------|
| `comprehensive` | The default. Humans and AI. | Full, narrative documentation. |
| `caveman` | AI agents, token budgets. | Token-condensed fragments, ~70% smaller. |
| `reference` | Library consumers. | API-manual: signature-dense, minimal narrative. |
| `tutorial` | New contributors. | Guided, beginner-friendly walkthroughs. |

List the available styles and the repo's current one:

```bash
repowise wiki-styles
```

#### Choosing and switching

At init (full mode), pick a style with a flag or the interactive prompt:

```bash
repowise init --wiki-style caveman
```

The choice is saved to `.repowise/config.yaml` as `wiki_style:`, so `update`
keeps regenerated pages in the same style.

Switching re-renders every page in the new voice. Use the dedicated command: it
reuses the existing index and git data, so nothing is re-resolved or re-blamed.

```bash
repowise restyle reference
```

In the web app, **Settings > Documentation style** does the same, and an
individual page can be regenerated in a one-off style from its **Regenerate**
control.

> Editing `wiki_style` in `config.yaml` by hand and running `repowise update`
> does **not** regenerate existing pages. Use `repowise restyle` to apply a
> style change.

#### Custom styles

Define your own under `.repowise/styles/<name>/style.yaml`:

```yaml
# .repowise/styles/terse/style.yaml
description: Ultra-terse internal style
onboarding_condenses: true        # also condense the onboarding pages
style_version: 1                  # bump when you edit this file to force regen
system_note: |
  Write for senior engineers who know the domain. Be extremely concise.
user_directive: |
  Write in TERSE style.
  - Keep every required ## heading; bodies are short fragments.
  - No filler, no restating the heading, no closing summary.
  - Keep code identifiers and paths verbatim.
```

Then apply it:

```bash
repowise restyle terse
```

A style may also ship per-page-type Jinja templates in
`.repowise/styles/<name>/templates/`, using the same filenames as the built-ins
(`file_page.j2` and so on). They override the built-in template for the page
types you supply, and anything you leave out falls back to the default.

Guard rails: style names must match `[a-z0-9][a-z0-9_-]*`, directive and note
text are length-bounded, and a style with neither a directive nor a note is
ignored. Built-in style names always take precedence over a custom directory of
the same name.

### Output language

`language` in `.repowise/config.yaml`, or `init --language <code>`, sets the
natural language of the wiki. It reaches both the model-written prose and the
headings and fixed sentences of the structure-rendered pages, for the languages
that have a label catalog. A supported language without one keeps English
headings on those pages while the model-written prose is still translated, and
an unknown code falls back to English with a warning.

Code, file paths and symbol names are never translated, in any language.

Changing the language later does not retranslate existing pages. Re-run
`init --force --language <code>` to rebuild the wiki in the new language.

## Accuracy and limits

Each page records two separate facts:

- **`provider_name`** answers *has a model written this page yet*. The docs
  tree's "not written yet" marker reads it. A page rendered from structure
  carries no `model_name`.
- **`confidence`** answers *how far should a reader trust the statements*. A
  structure-rendered page is `1.0`, because everything on it is extracted from
  the code. A model-written page is `0.8`, a checked summary rather than an
  extraction. A `0.3` marks a page that was meant to carry prose and lost it to
  a provider outage. Nothing gates on the value.

## Where it shows up

- **Agents**: `get_answer` retrieves and quotes from it, `search_codebase` ranks
  it, and `get_context` pulls the page for a file or symbol. Full-text search
  works with no embedder, and semantic search needs one configured. A module
  page's agent digest (the questions it answers, its concept index, public API
  and git signals) is returned by `get_context` as `digest_md` with
  `include=["full_doc"]`.
- **CLI**: `repowise ask`, `repowise search`, `repowise context`.
- **Dashboard**: `repowise serve`, then the Docs tab.
- **Files**: `repowise export --format markdown|html|json`, written to
  `.repowise/export` by default.

## See also

- [`INTELLIGENCE_LAYERS.md`](INTELLIGENCE_LAYERS.md) for how this layer sits
  next to graph, git, decisions and code health.
- [`CONFIG.md`](../reference/CONFIG.md) for `wiki_style`, `language`,
  `max_file_pages` and the rest of the generation settings.
- [`CLI_REFERENCE.md`](../reference/CLI_REFERENCE.md) for `init`, `update`,
  `generate`, `restyle`, `wiki-styles` and `export` in full.
- [`AUTO_SYNC.md`](../scale/AUTO_SYNC.md) for keeping the wiki fresh
  automatically on every commit.
