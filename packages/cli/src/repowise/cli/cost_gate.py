"""Shared LLM-cost confirmation gate.

Both ``repowise init`` and ``repowise generate`` put a spend estimate in front
of the user and ask before running a model. The gate constant, the declined
signal, and the confirm/format helpers used to live in ``init_cmd/generation``;
they now live here so the two commands share one gate rather than one importing
the other's internals.
"""

from __future__ import annotations

from typing import Any

import click

from repowise.cli.errors import reasoned_error
from repowise.cli.helpers import console

# The LLM-cost confirmation threshold. A run whose estimate exceeds this asks
# for confirmation (unless ``--yes``); below it generation proceeds silently.
COST_GATE_USD = 2.00

# The point where Enter-through stops meaning yes. Between COST_GATE_USD and
# this, the gate is an FYI on a run the user just configured and the default
# continues it. Past it, a mis-keyed Enter is an expensive mistake, so the
# default flips and approval has to be typed.
COST_GATE_HARD_USD = 25.00


class CostGateDeclined(Exception):  # noqa: N818 — a control-flow signal, not an error
    """Raised when the user answers No at the LLM-cost confirmation prompt.

    Carries no payload — the caller just needs to know that generation was
    declined so it can persist state in index-only shape (no docs) and
    return cleanly. Using an exception (vs. a sentinel return value) lets
    us bail out of nested generation flows without rethreading return
    types through every helper.
    """


def _is_noninteractive_stream() -> bool:
    """True when stdin is not a terminal or ``--progress json`` owns stdout.

    Not ``isatty()``: on Windows it is true for ``< NUL``, how agents start a
    command, and the prompt then fails on an empty read.
    """
    from repowise.cli._stdio import stdin_is_console
    from repowise.cli.agent_events import active

    return not stdin_is_console() or active() is not None


def confirm_cost_gate(
    message: str, *, estimated_usd: float | None = None, keeps_docs: bool = False
) -> bool:
    """Render the cost-gate prompt with visual padding. True means "spend it".

    Click's plain ``confirm`` interleaves with the trailing line of any
    prior Rich output (progress-bar frames, status spinners), making the
    confirm glyphs hard to spot — users have walked past it and approved
    a $14 bill thinking they were still in cost-estimate territory. A
    blank line + horizontal rule cleanly separates the prompt from
    whatever was printed above it.

    Default is Yes: the user just picked a coverage tier with the cost
    range printed next to it, so Enter-through should continue the run
    they configured — the gate exists to make the spend visible, not to
    interrupt it. Above :data:`COST_GATE_HARD_USD` that reverses, because
    Enter-through approving a bill that size is the footgun the padding
    above was added to prevent, and a default cannot be the safe answer
    and the expensive one at the same time.

    Declining is not a dead end and the prompt now says so: the caller
    renders the wiki from structure instead, so No costs the user the written
    prose on the subsystem pages, not their wiki. With *keeps_docs* the caller
    leaves the pages a model already wrote as they are, and the prompt says that.

    Never prompts when stdin is not a terminal. There is nothing to read
    there, and ``click.confirm`` would raise ``Abort``. Callers reach this
    only after :func:`cost_gate_blocks` has already ruled out the no-terminal
    case (it raises an actionable error there instead), so this branch is a
    backstop for a direct caller rather than the main path.
    """
    console.line()
    console.rule(style="yellow")
    console.print(
        "  [dim]No keeps the documentation a model already wrote: no model, no spend.[/dim]"
        if keeps_docs
        else "  [dim]No builds the same wiki from structure instead: no model, "
        "no spend. Add a key and run [bold]repowise generate[/bold] to write "
        "the subsystem pages later.[/dim]"
    )
    if _is_noninteractive_stream():
        instead = "keeping the written documentation" if keeps_docs else "building from structure"
        console.print(
            f"  [dim]Not a terminal, so nothing to ask: {instead}. "
            "Re-run with --yes to accept the cost and write the subsystem pages "
            "with a model.[/dim]"
        )
        return False
    default = True
    if estimated_usd is not None and estimated_usd > COST_GATE_HARD_USD:
        console.print(
            f"  [yellow]This is over ${COST_GATE_HARD_USD:.0f}.[/yellow] "
            "[dim]Answer yes explicitly to approve it.[/dim]"
        )
        default = False
    return click.confirm(message, default=default)


def cost_gate_declined(est: Any, *, yes: bool, message: str, keeps_docs: bool = False) -> bool:
    """Return ``True`` when the run should skip generation on cost grounds.

    Only prompts when the estimate clears :data:`COST_GATE_USD` and ``--yes``
    was not passed; a declined prompt yields ``True``. Prefer
    :func:`cost_gate_blocks`, which additionally handles the no-terminal case.
    """
    if est.estimated_cost_usd <= COST_GATE_USD or yes:
        return False
    return not confirm_cost_gate(
        message, estimated_usd=est.estimated_cost_usd, keeps_docs=keeps_docs
    )


def cost_gate_blocks(
    est: Any, *, yes: bool, message: str, defer_without_terminal: bool = False
) -> bool:
    """Return ``True`` when the run must not spend, ``False`` to proceed.

    The single cost question, shared by ``init``, ``generate`` and
    ``update --full``. Its non-interactive contract is the one an agent depends
    on:

    - ``--yes``, or an estimate at or under :data:`COST_GATE_USD`: never blocks.
      A cheap run the user configured is not worth an interruption.
    - Over the gate with no terminal to confirm on and no ``--yes``: raises an
      actionable error naming ``--yes``, rather than hanging on a prompt nothing
      will answer or silently spending money no one approved.
    - Over the gate on a terminal: asks (default yes, flipping past
      :data:`COST_GATE_HARD_USD`) and blocks when the user declines.

    ``defer_without_terminal`` turns the no-terminal error into a plain block,
    for a caller with a free fallback (``update`` rebuilding the wiki after an
    upgrade keeps the current pages and asks again on the next run).
    """
    if est.estimated_cost_usd <= COST_GATE_USD or yes:
        return False
    if _is_noninteractive_stream():
        if defer_without_terminal:
            return True
        raise reasoned_error(
            f"This would spend about {format_cost(est)} and there is no terminal "
            "to confirm on. Re-run with --yes to accept the cost, or with "
            "--no-prose to build the wiki from structure for free.",
            reason="cost_gate_no_tty",
        )
    return not confirm_cost_gate(message, estimated_usd=est.estimated_cost_usd)


def spend_phrase(est: Any, concurrency: int | None = None) -> str:
    """``Estimated $1.20 USD``, or for a subscription CLI its quota and time.

    A subscription seat prices at $0.00 per token, which reads as free; what
    it really spends is plan usage and wall time, so that is what it shows.
    *concurrency* is the run's ``--concurrency``; ``None`` means the CLI's own
    process limit decides.
    """
    from repowise.core.providers.llm.specs import PROVIDER_SPECS

    spec = PROVIDER_SPECS.get(getattr(est, "provider_name", "") or "")
    if spec is not None and spec.agent:
        from repowise.cli.ui.subscription import model_call_count, subscription_estimate

        calls = model_call_count(est.plans)
        text = subscription_estimate(spec.name, calls, concurrency)
        return text[0].upper() + text[1:]
    return f"Estimated [bold]{format_cost(est)}[/bold]"


def format_cost(est: Any) -> str:
    """Render an estimate as a human-readable USD string (range when known)."""
    if est.cost_range is not None:
        cost_str = (
            f"${est.cost_range.low:.2f} - ${est.cost_range.high:.2f} USD "
            f"(median ${est.estimated_cost_usd:.2f})"
        )
        if est.is_calibrated:
            # Not "[calibrated]": the result is interpolated into Rich markup,
            # which parses square brackets as a style tag and renders an
            # unknown one as nothing at all.
            cost_str += " (calibrated on this repo's history)"
        return cost_str
    return f"${est.estimated_cost_usd:.2f} USD"


def embedding_note(est: Any) -> str | None:
    """One line on the embedding share of *est*, ``None`` when none was priced."""
    embedder = getattr(est, "embedder", "")
    if not embedder or embedder == "mock":
        return None
    pages = f"{est.total_pages:,} pages"
    usd = est.embedding_cost_usd
    if not usd:
        return f"Embedding {pages} with {embedder} adds no cost."
    amount = "under $0.01" if usd < 0.01 else f"about ${usd:.2f}"
    return f"Includes {amount} USD to embed {pages} with {embedder}."
