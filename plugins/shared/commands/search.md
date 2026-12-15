---
frontmatter: |
    description: Search the Repowise wiki using natural language, full-text, or symbol search.
    allowed-tools: Bash(repowise search:*), Read
    disable-model-invocation: true
---

# Repowise Search

Search the codebase wiki.

## Usage

If $ARGUMENTS is empty, ask: "What are you looking for? You can search with natural language like 'how does authentication work' or 'where is rate limiting handled'."

If $ARGUMENTS is provided, run:
```
repowise search "$ARGUMENTS"
```

## Search modes

The default mode is `auto`: an identifier goes to the symbol index, prose to fused keyword and semantic search. You can specify a mode:

- `--mode fulltext`: fused keyword and semantic search, the same search as `--mode semantic`
- `--mode semantic`: fused keyword and semantic search. The semantic half needs an embedding provider; without one it warns and shows full-text results. If it errors, suggest running `{{cmd:reindex}}` first.
- `--mode symbol`: fuzzy match on symbol names (functions, classes, variables)
{{only:claude-code,codex}}
- `--mode concept`, `--mode path`, `--mode hybrid`: the `search_codebase` modes of the same names
{{end}}
{{only:pi}}
- `--mode concept`, `--mode path`, and `--mode hybrid` select the search mode.
{{end}}

Other flags:
- `--limit N`: max results (default: 5)
- `--format json`, or `--full` for the complete tool payload
- In a workspace: `--repo <alias>` for one repo, `--all` for every indexed repo, `--no-workspace` for this repo only

## Present results

Show results as a clean list with the page title, type, and a brief snippet.

## When search comes up empty

Search reads the documentation pages, and an index built from code has them
too, so an empty result is usually not missing documentation.

- **No pages at all** means the index never finished, or the repo is Index
  only (`--mode fast`), the one mode with no documentation. Suggest
  `repowise update --full` (no API key needed), or `repowise init --resume` if
  a previous run was interrupted.
- **Pages exist but semantic search finds nothing** means the pages were
  embedded with the keyless `mock` embedder, which keeps full-text search
  working and leaves semantic search off. Suggest
  `repowise reindex --embedder <name>` once an embedder key is set (the user
  sets it, never in the chat). Full-text and symbol search (`--mode symbol`)
  work regardless.
