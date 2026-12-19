---
name: codebase-exploration
description: Explore this codebase, its architecture, where code lives and how a module works.
---

# Codebase Exploration with Repowise

Use Pi's read, grep and glob tools for exact identifiers, strings and paths. Use the Repowise CLI to trace code, find callers, and check risk and decisions.

## Which command to run

| You want… | Run |
|---|---|
| Orientation in an unfamiliar repo | `repowise ask "what are the main modules and entry points?"` |
| How X works or flows end to end | `repowise ask "how does X work?"` |
| Callers before a rename | `repowise context "<symbol>" --include references` |
| What breaks if a file changes | `repowise risk --target <file>` |
| Why a file is shaped this way | `repowise why <file>` |
| Risk and quality before finishing | `repowise risk <base>..HEAD` and `repowise health --score <file> --against <base>` |
| A concept or related symbols | `repowise search "<query>"` |
| A triage card or exact source | `repowise context <file>` or `repowise symbol "path/to/file.py::Name"` |

Cite paths from high-confidence answers. For medium or low confidence, inspect
the suggested paths with `repowise context` and read the relevant source. For
concept searches, follow the most relevant hits before reading full bodies.

## Trust signals — verify when

- `_meta.stale_warning` is present (the index has diverged from HEAD), or
- `confidence` is `medium`/`low`, or
- a concept result's `sources` is only `fts` (a keyword match, no semantic hit).

Otherwise the response is current — act on it.

## Error handling

- "No repositories found. Run 'repowise init' first." → suggest `/repowise-init`.
  Add `--no-editor-setup` if this repo is a scratch clone, a fixture, or a
  worktree, so `init` writes nothing outside `.repowise/` (no editor config,
  agent hooks or git hook).
- If search comes back empty, try `repowise context` with explicit paths. A template-rendered wiki may need model-written pages for richer semantic search.
