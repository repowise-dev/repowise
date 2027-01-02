"""How ``repowise init`` ends: ready, finished with gaps, or interrupted."""

from __future__ import annotations

from typing import Any, NoReturn

from rich.markup import escape

from repowise.cli.exit_codes import EXIT_DEGRADED, EXIT_INTERRUPTED, IntendedExit
from repowise.cli.helpers import console
from repowise.cli.ui import WARN
from repowise.core.paste import paste_word

#: What a run stopped by Ctrl-C is continued with.
RESUME_COMMAND = "repowise init --resume"

_NO_TERMINAL = (
    "because the estimate needed confirmation and there was no terminal. "
    "Re-run with --yes to accept the cost"
)
#: The cost gate could not ask, so the model did not run.
COST_UNCONFIRMED_BUILT = f"documentation built from code, {_NO_TERMINAL}"
COST_UNCONFIRMED_KEPT = f"documentation kept as it was, {_NO_TERMINAL}"


def exit_interrupted(command: str = RESUME_COMMAND) -> NoReturn:
    """Ctrl-C at any point: one line, then the shell's interrupt code."""
    from repowise.cli import agent_events
    from repowise.cli.hints import maybe_hint
    from repowise.cli.ui import mascot

    events = agent_events.active()
    if events is not None:
        events.summary(
            agent_events.summary_fields(agent_events.STATUS_INTERRUPTED, next_commands=[command])
        )
    console.print()
    console.print(
        mascot.mini_text(mascot.INTERRUPTED),
        f"[{WARN}]Interrupted.[/] Indexed work so far is saved. Run "
        f"[bold]{command}[/] to continue where it stopped.",
    )
    maybe_hint("interrupt")
    raise SystemExit(EXIT_INTERRUPTED)


def exit_on_gaps(gaps: list[str]) -> None:
    """Exit degraded when any gap is left; everything is already saved."""
    if not gaps:
        return
    from repowise.cli.platform import telemetry

    telemetry.add_command_outcome(gap_kinds=",".join(sorted({gap_kind(g) for g in gaps})))
    # Escaped: a gap can quote a page id, and a path such as ``app/[slug]``
    # would otherwise be read as markup and drop out of the fix command.
    console.print(f"[{WARN}]Finished with gaps:[/] {escape('; '.join(gaps))}.", highlight=False)
    raise IntendedExit(EXIT_DEGRADED, "degraded")


#: Gap text -> the fixed label telemetry reports, first match wins. Read from
#: the phrases this package writes, so the label never carries the gap's text.
#: ``docs_failed`` is checked first: its line quotes an exception message.
_GAP_KINDS = (
    ("documentation not written (", "docs_failed"),
    (_NO_TERMINAL, "cost_unconfirmed"),
    ("failed to generate", "pages_failed"),
    ("Embedding failed", "embed_failed"),
    ("warning(s) while indexing", "index_warnings"),
    ("repo(s) failed to index", "repos_failed"),
)


def gap_kind(gap: str) -> str:
    """The fixed telemetry label for one gap line, ``other`` when none fits."""
    return next((kind for marker, kind in _GAP_KINDS if marker in gap), "other")


#: Indexing warning text -> the fixed label of the step that warned, first
#: match wins. ``index_warnings`` alone cannot say which step degraded a run,
#: so telemetry also reports these. Read from the phrases the pipeline writes;
#: the label never carries the warning's text.
_WARNING_KINDS = (
    # First: a checkpoint line names the analyses it would recompute.
    ("checkpoint not saved", "checkpoint"),
    ("partial clone", "git_partial_clone"),
    ("Git indexing skipped", "git"),
    ("the parser could not finish", "parse_skipped"),
    ("No parser installed", "grammar_missing"),
    ("grammar unavailable", "grammar_missing"),
    ("tree-sitter queries", "grammar_queries"),
    ("Graph build skipped", "graph_resolve"),
    (" failed after ", "graph_step"),
    ("Tech stack detection", "graph_frameworks"),
    ("Framework edge detection", "graph_frameworks"),
    ("Dynamic edge hints", "graph_frameworks"),
    ("External dependency manifests", "manifests"),
    ("API contract detection", "api_contracts"),
    ("Execution flow tracing", "flows"),
    ("Dead code detection", "dead_code"),
    ("Documentation drift", "doc_drift"),
    ("overage", "coverage"),
    ("did not map", "coverage"),
    ("Health analysis", "health"),
    ("ecision", "decisions"),
)


def _lead(text: str) -> str:
    """A warning's own phrase, before the ``: <exception>`` most of them end on.

    Matching the whole line would let an exception message that mentions, say,
    coverage relabel a health warning.
    """
    return text.split(": ", 1)[0]


def warning_kinds(warnings: list[str]) -> str:
    """The sorted, comma-joined labels of the steps that warned, ``other`` for unknown text."""
    return ",".join(
        sorted(
            {
                next((kind for marker, kind in _WARNING_KINDS if marker in _lead(text)), "other")
                for text in warnings
            }
        )
    )


def add_warning_gap(run: Any, count: int, doing: str) -> None:
    """Count a step's warnings, already in ``run.run_warnings``, as work the run could not do."""
    from repowise.cli.platform import telemetry

    run.gaps.append(f"{count:,} warning(s) while {doing} (see above)")
    telemetry.add_command_outcome(warning_kinds=warning_kinds(run.run_warnings))


#: Up to this many failed pages are named one by one in the fix command.
_NAMED_FAILED_PAGES = 3


def failed_pages_gap(page_ids: list[str], *, from_code: bool = False) -> str:
    """The gap line for pages the run did not write, ending on the command that writes them.

    The documented contract for exit 2 is that the last line names the gap
    and its fix. A few pages are named exactly; past that, ``--unwritten``
    picks up every page still on its placeholder. ``generate`` writes only the
    model-written page types, so any other failure is left to ``--resume``.
    A run that built its documentation from code (*from_code*) is resumed the
    same way: ``generate`` needs a model, which such a run did not use and a
    keyless machine does not have.
    """
    from repowise.core.generation.models import MODEL_WRITTEN_PAGE_TYPES

    count = len(page_ids)
    words = [paste_word(p) for p in page_ids]
    if from_code:
        command = "repowise init --resume --no-prose"
    elif any(p.split(":", 1)[0] not in MODEL_WRITTEN_PAGE_TYPES for p in page_ids):
        command = "repowise init --resume"
    elif count <= _NAMED_FAILED_PAGES and None not in words:
        command = "repowise generate " + " ".join(f"--page {w}" for w in words)
    else:
        command = "repowise generate --unwritten"
    noun = "page" if count == 1 else "pages"
    pronoun = "it" if count == 1 else "them"
    return f"{count:,} {noun} failed to generate; write {pronoun} with: {command}"


def run_gaps(
    *,
    failed_page_ids: list[str],
    embed_error: str | None,
    from_code: bool = False,
) -> list[str]:
    """What a finished run was asked for and did not get, one phrase each."""
    gaps = []
    if failed_page_ids:
        gaps.append(failed_pages_gap(failed_page_ids, from_code=from_code))
    if embed_error:
        gaps.append(embed_error.rstrip("."))
    return gaps
