# Data-driven output filters

Each `*.toml` in this directory defines one command filter as pure data. A
single generic applier (`repowise.core.distill.toml_filter.TomlFilter`)
interprets every definition, so adding coverage for a new command family is a
data file plus inline tests, not a Python module and a round of router/config/
doctor edits.

Files here load once, after the hand-written Python filters, via
`FilterRegistry._ensure_loaded()`. Ordering is stable (sorted by filename) so
content-sniff tie-breaks are deterministic.

## A run that may have failed is never shortened

The applier enforces this, not the definitions, for every failure it can see. On a non-zero exit, on any line
that `is_error_line` classifies as an error, or when a `|`, `||` or `;` in the
command may hide the exit code, the full output is printed. The check runs before
any line is dropped, so a definition can only shorten a good run.

## Fields

Top-level tables:

| Table | Purpose |
|-------|---------|
| `[meta]` | Test metadata. `savings_floor` is the CI median-savings floor over this file's inline cases (default 60). |
| `[filters.<name>]` | One filter definition. `<name>` is the registry/ledger name and must match the `rewrite_hook.py` family entry. |
| `[[tests.<name>]]` | Inline cases (`name`, `input`, `expected`) run in CI by `test_toml_filters.py`. |

Filter fields (all optional except a `match_*`):

| Field | Type | Effect |
|-------|------|--------|
| `description` | str | Human summary. |
| `priority` | int | Lower runs first when several filters match (default 50). |
| `min_lines` | int | Outputs shorter than this are never distilled (default 8). |
| `match_command` | regex | Route when the normalized command matches. |
| `match_content` | regex | Route by content when the command is unknown (surfaces that see only bytes). |
| `needs_content` | bool | Shorten only output that `match_content` recognizes, also when the command matched. Anything else is printed in full. |
| `strip_lines_matching` | list[regex] | Drop matching lines. Every other line stays, so list only what is surely noise. |
| `strip_blocks` | list[{start, end}] | Drop the lines from a `start` match to the next `end` match, both included. Without an `end` only the other rules apply. |
| `no_op_lines_matching` | list[regex] | Also dropped. An output of only these lines is rendered as `on_empty`. |
| `truncate_lines_at` | int | Truncate long lines to this width with an ellipsis. |
| `max_lines` / `tail_lines` | int | Cap head / tail line counts (lines with a location in the middle are retained). |
| `on_empty` | str | Rendering when the output is no-op lines, blank lines aside (e.g. `install: every listed requirement was already satisfied`). When other dropped lines leave nothing, the full output is printed. |

## Adding a filter

1. Write `<family>.toml` with a `match_command` (and usually a `match_content`)
   plus inline `[[tests.<family>]]` cases and a `[meta] savings_floor`.
2. Add a plain-regex row for the family to `FAMILY_PATTERNS` in
   `packages/cli/src/repowise/cli/rewrite_hook.py` so live commands get
   rewritten (that table is a stdlib-only hot-path mirror; no core import).
3. Add a routing row to `test_toml_filters.py::test_routing_no_regression`.

If a filter needs behavior no field covers, add the field to the applier once
(not per-filter) and document it in the table above.
