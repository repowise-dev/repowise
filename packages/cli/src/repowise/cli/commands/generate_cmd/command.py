"""``repowise generate`` - write the subsystem (concept) pages with a model.

The single, cost-gated entry point for turning subsystem stubs into LLM prose, or
regenerating written ones. It writes only the model-written page types (the
concept tree and the overview); a structural page id is an error. Selection is
explicit: all / unwritten / stale / path / page, unioned. A bare ``generate`` on
a terminal prints the wiki state and writes the unwritten subsystem pages; piped
/ ``--yes`` / flagged runs default to ``--unwritten``. The cascade mode decides
what happens to the pages that summarize a regenerated concept page.
"""

from __future__ import annotations

import contextlib
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import click
from rich.markup import escape

from repowise.cli._setup import configure_cli_logging
from repowise.cli._stdio import stdin_is_console
from repowise.cli.errors import failed_exit, reasoned_error
from repowise.cli.helpers import (
    config_fingerprint,
    console,
    load_config,
    load_state,
    resolve_max_file_pages,
    resolve_provider_or_prompt,
    resolve_reasoning,
    resolve_repo_path,
    run_async,
    save_config_partial,
    save_state,
)
from repowise.cli.platform import telemetry
from repowise.cli.providers import model_run_embedder
from repowise.cli.ui import load_dotenv
from repowise.cli.ui.mode_names import provider_model
from repowise.core.cost_estimator import STRUCTURAL_PAGE_TYPES
from repowise.core.decision_lanes import set_pending_decision_lanes
from repowise.core.docs_mode import docs_mode_state_fields, resolve_docs_mode
from repowise.core.generation.page_selection import PageSelectionIntent
from repowise.core.pipeline.incremental.prune import PRUNE_HOLD_MESSAGE, PRUNE_REFUSED_AT
from repowise.core.redaction import redact_secrets
from repowise.core.repo_config import config_dependency_fingerprints, move_config_fingerprints
from repowise.core.settings.model import flag

from ..decision_lanes import print_lane_estimate
from .engine import (
    NO_DOCUMENTATION_MESSAGE,
    has_documentation,
    record_refusal,
    run_scoped_generation,
)


def _build_intent(
    *,
    all_pages: bool,
    unwritten: bool,
    stale: bool,
    paths: tuple[str, ...],
    page_ids: tuple[str, ...],
) -> PageSelectionIntent:
    """Turn the CLI flags into an intent, defaulting to ``--unwritten``.

    No selection flag means "upgrade everything still on a template", the case
    an index-only user reaches for.
    """
    intent = PageSelectionIntent(
        all_pages=all_pages,
        unwritten=unwritten,
        stale=stale,
        path_globs=paths,
        page_ids=page_ids,
    )
    if intent.is_empty():
        return PageSelectionIntent(unwritten=True)
    return intent


def _reject_structural_page_ids(page_ids: tuple[str, ...]) -> None:
    """Error clearly when an explicit ``--page`` names a structural page.

    A ``file_page`` (or any other structural type) is rendered from the code, so
    there is nothing for a model to write. Naming one is almost always a
    misunderstanding, and a silent no-op would hide it, so it is a clear error
    pointing at the command that does refresh those pages.
    """
    bad: list[str] = []
    for pid in page_ids:
        prefix, _, target = pid.partition(":")
        if prefix in STRUCTURAL_PAGE_TYPES:
            bad.append(pid)
        elif prefix == "onboarding":
            from repowise.core.generation.onboarding import get_spec

            slot = target.removeprefix("onboarding/").strip("/")
            spec = get_spec(slot)
            if spec is not None and spec.deterministic:
                bad.append(pid)

    if bad:
        joined = ", ".join(bad)
        raise reasoned_error(
            f"These pages are built from code, not written by a model, so generate "
            f"has nothing to write for them: {joined}. They refresh on update.",
            reason="structural_page",
            next_step="repowise update",
        )


def _signed_in_cli(repo_path: Path) -> str | None:
    """A signed-in agent CLI on a paid plan to write with, when nothing else names a provider.

    Only when no flag, config, environment or key resolves one: a key the user
    already set keeps winning, as it always has. Only a login billed to a plan
    quota is picked unasked, so a bare run never starts metered spend on its
    own; any other login stays one ``--provider`` away. The run says what it
    draws on before the cost question.
    """
    from repowise.core.providers.llm.subscription import detect_free_route

    route = detect_free_route(repo_path)
    if route is None:
        return None
    console.print(
        f"No provider configured, so this run {route.uses(timed=False)}. "
        "Pass [cyan]--provider[/cyan] to choose another."
    )
    return route.provider


def _key_source(repo_path: Path, provider_name: str) -> str:
    """`` (key from env:ANTHROPIC_API_KEY)`` when the provider was picked by its key alone."""
    from repowise.core.providers.llm.resolve import resolve_api_key, resolve_llm

    if resolve_llm(repo_path).provider_source != "autodetect":
        return ""
    _key, source = resolve_api_key(provider_name, repo_path)
    return f" (key from {escape(source)})" if source else ""


def _dry_run_provider(
    provider_name: str | None, model: str | None, repo_path: Path, reasoning: str | None
) -> Any | None:
    """The configured provider for a ``--dry-run``, or ``None`` when there is none.

    A dry run never prompts and never needs a key; without a provider it prints
    the plan without a price.
    """
    try:
        return resolve_provider_or_prompt(
            provider_name, model, repo_path, reasoning=reasoning, interactive=False
        )
    except click.ClickException as exc:
        # Only "nothing configured" is keyless; a broken provider is a real error.
        if getattr(exc, "reason", None) != "no_provider_configured":
            raise
        return None


def _make_gate(dry_run: bool, embedder: str | None = None):
    """Return the ``gate_cost`` callback the engine invokes before generating.

    Prints the estimate, stops on ``--dry-run``, and enforces the LLM-cost
    confirmation (reusing init's gate constants). Returns True to proceed.
    """

    def gate_cost(
        cost_plans: Any,
        provider: Any,
        repo_path: Path,
        *,
        yes: bool,
        dry_run: bool,
        decisions: Any = None,
    ) -> bool:
        from repowise.cli.commands.init_cmd.generation import cost_gate_blocks, embedding_note
        from repowise.cli.cost_gate import spend_phrase
        from repowise.cli.providers.embedders import resolve_embedding_model
        from repowise.core.cost_estimator import estimate_cost
        from repowise.core.setup_state import record_docs_priced

        from ..decision_lanes import with_lane_plan

        if provider is None:
            _print_unpriced_plan(cost_plans, decisions, repo_path)
            # With no model there is no price to wait for: the plan was shown,
            # so the onboarding step that asked for it moves on.
            record_docs_priced(repo_path)
            console.print("[dim]Dry run, nothing generated.[/dim]")
            telemetry.add_command_outcome(outcome="dry_run")
            return False

        est = None
        try:
            # One estimate prices pages and decision calls together.
            est = estimate_cost(
                with_lane_plan(cost_plans, decisions),
                provider.provider_name,
                provider.model_name,
                repo_path=repo_path,
                embedder=embedder,
                embedding_model=(
                    resolve_embedding_model(embedder, repo_path=repo_path) if embedder else None
                ),
            )
        except Exception as exc:
            console.print(f"[yellow]Cost estimate unavailable ({exc}).[/yellow]")

        if est is not None:
            # Seeing the price settles the onboarding step that asked for it.
            record_docs_priced(repo_path)
            _print_page_line(cost_plans, f" with [cyan]{provider.model_name}[/cyan]")
            print_lane_estimate(decisions, provider)
            console.print(f"{spend_phrase(est)}.")
            embedding = embedding_note(est)
            if embedding:
                console.print(f"[dim]{embedding}[/dim]")

        if dry_run:
            console.print("[dim]Dry run, nothing generated.[/dim]")
            telemetry.add_command_outcome(outcome="dry_run")
            return False

        if est is not None and cost_gate_blocks(est, yes=yes, message="  Generate at this cost?"):
            console.print("[yellow]Aborted.[/yellow] Nothing generated.")
            record_refusal("declined")
            return False
        return True

    return gate_cost


@click.command("generate")
@click.argument("path", required=False, default=None)
@click.option("--all", "all_pages", is_flag=True, default=False, help="Regenerate every page.")
@click.option(
    "--unwritten",
    is_flag=True,
    default=False,
    help="Write every unwritten page. The default when no selection is given.",
)
@click.option("--stale", is_flag=True, default=False, help="Regenerate pages marked stale.")
@click.option(
    "--path",
    "path_globs",
    multiple=True,
    help="Restrict to pages under a path prefix or glob (repeatable).",
)
@click.option(
    "--page",
    "page_ids",
    multiple=True,
    help="An explicit page id to generate (repeatable).",
)
@click.option(
    "--cascade",
    type=click.Choice(["none", "dependents", "full"]),
    default=None,
    help=(
        "What to do with the overview / layer pages that summarize a regenerated "
        "concept page. Default: dependents."
    ),
)
@click.option("--provider", "provider_name", default=None, help="LLM provider name.")
@click.option("--model", default=None, help="Model identifier override.")
@click.option("--reasoning", default=None, help="Reasoning mode override.")
@click.option("--concurrency", type=int, default=12, help="Max concurrent LLM calls.")
@click.option(
    "--dry-run", is_flag=True, default=False, help="Print the plan and estimate; generate nothing."
)
@click.option("--yes", "-y", is_flag=True, default=False, help="Skip the cost confirmation.")
@click.option("--verbose", "-v", is_flag=True, default=False, help="Show pipeline debug logs.")
def generate_command(
    path: str | None,
    all_pages: bool,
    unwritten: bool,
    stale: bool,
    path_globs: tuple[str, ...],
    page_ids: tuple[str, ...],
    cascade: str | None,
    provider_name: str | None,
    model: str | None,
    reasoning: str | None,
    concurrency: int,
    dry_run: bool,
    yes: bool,
    verbose: bool,
) -> None:
    """Write the concept pages with a model. Bare `generate` writes the stubs.

    Select with --all (rewrite the prose) / --unwritten (write the concept pages
    still on a stub) / --stale / --path / --page. With no flag on a terminal,
    a bare run shows the wiki's state and writes the unwritten concept pages
    after the single cost question. --page / --path resolve only to pages a model
    writes; naming a structural (file / symbol / api / infra / cycle / layer)
    page is an error, since those refresh on `repowise update`.

    With no provider set, a key it finds is used, else a signed-in Claude
    Code on a paid plan; the run names which. The provider is saved to
    .repowise/config.yaml once it has written a page.

    Examples:

    
      repowise generate                 # write the unwritten concept pages
      repowise generate --unwritten     # same, explicitly
      repowise generate --all           # rewrite the prose on every concept page
      repowise generate --path src/api  # just the concept pages under src/api
      repowise generate --page module_page:src/api --cascade none
    """
    configure_cli_logging(verbose=verbose)
    run_generate(
        path,
        all_pages=all_pages,
        unwritten=unwritten,
        stale=stale,
        path_globs=path_globs,
        page_ids=page_ids,
        cascade=cascade,
        provider_name=provider_name,
        model=model,
        reasoning=reasoning,
        concurrency=concurrency,
        dry_run=dry_run,
        yes=yes,
    )


def run_generate(
    path: str | None,
    *,
    all_pages: bool = False,
    unwritten: bool = False,
    stale: bool = False,
    path_globs: tuple[str, ...] = (),
    page_ids: tuple[str, ...] = (),
    cascade: str | None = None,
    provider_name: str | None = None,
    model: str | None = None,
    reasoning: str | None = None,
    concurrency: int = 12,
    dry_run: bool = False,
    yes: bool = False,
) -> Any:
    """The body of ``repowise generate``; ``update --full`` runs it with ``stale=True``.

    Returns the run's outcome, or None when nothing was generated.
    """
    repo_path = resolve_repo_path(path)
    load_dotenv(repo_path)
    state = load_state(repo_path)
    if not state:
        from repowise.core.workspace.config import WORKSPACE_CONFIG_FILENAME

        if (repo_path / WORKSPACE_CONFIG_FILENAME).is_file():
            raise reasoned_error(
                f"{repo_path} is a workspace, and `repowise generate` writes one repo at a time. "
                "Run it inside a repo, or pass that repo's path.",
                reason="no_index",
            )
        raise reasoned_error(
            f"No index found at {repo_path}. Run `repowise init` first.", reason="no_index"
        )
    if not dry_run and PRUNE_REFUSED_AT in state:
        raise reasoned_error(PRUNE_HOLD_MESSAGE, reason="prune_held")

    cfg = load_config(repo_path)
    # Before the provider prompt, which can already save an answer to config.yaml.
    config_before = (config_fingerprint(repo_path), config_dependency_fingerprints(repo_path))

    # An explicit page id must name a page a model writes. Caught up front so a
    # `--page file_page:...` is a clear error, not a silent no-op deep in resolve.
    _reject_structural_page_ids(page_ids)

    intent, interactive, cascade_mode = _selection(
        all_pages=all_pages,
        unwritten=unwritten,
        stale=stale,
        path_globs=path_globs,
        page_ids=page_ids,
        cascade=cascade,
        yes=yes,
    )

    # Checked first: with nothing to write, a missing key is not the reason.
    if not run_async(has_documentation(repo_path)):
        console.print(NO_DOCUMENTATION_MESSAGE)
        record_refusal("no_documentation")
        return None

    provider = _generate_provider(
        provider_name, model, repo_path, reasoning, dry_run=dry_run, yes=yes
    )
    config = _generation_config(cfg, concurrency, reasoning)
    exclude_patterns = list(cfg.get("exclude_patterns") or [])

    embedder_name, embedder_upgraded = _announce_embedder(cfg, repo_path, provider)

    start = time.monotonic()
    from repowise.core.update_lock import holding_update_lock

    with contextlib.nullcontext(True) if dry_run else holding_update_lock(repo_path) as locked:
        if not locked:
            raise reasoned_error(
                "Another update is writing this index. Retry generate when it finishes.",
                reason="update_running",
            )
        outcome = run_async(
            run_scoped_generation(
                repo_path,
                provider,
                config,
                intent=intent,
                cascade_mode=cascade_mode,  # type: ignore[arg-type]
                exclude_patterns=exclude_patterns,
                embedder_name=embedder_name,
                yes=yes,
                dry_run=dry_run,
                gate_cost=_make_gate(dry_run, embedder_name or "mock"),
                check_provider=_provider_check(provider, resolve_reasoning(reasoning, cfg), repo_path),
                interactive=interactive,
            )
        )

        if outcome is None:
            return None  # nothing generated, dry run, or declined — messaging already printed

        _write_state(
            repo_path,
            state,
            provider,
            outcome,
            embedder=embedder_name,
            config_before=config_before,
        )
        # Telemetry never ends a run whose pages are already saved.
        with contextlib.suppress(Exception):
            _record_written(outcome)

        _report_outcome(outcome, time.monotonic() - start)
        nothing_written = _wrote_nothing_and_failed(outcome)
        if embedder_upgraded and not nothing_written:
            _reembed_after_upgrade(repo_path, embedder_name)
    if nothing_written:
        # A scheduled run must be able to tell "every page failed" (no sign-in,
        # a dead key) from success. Partial success keeps 0: its pages are kept.
        console.print(
            "[red]No page was written: every planned page failed.[/red] Fix the cause "
            "above, then run [cyan]repowise generate --unwritten[/cyan]."
        )
        with contextlib.suppress(Exception):
            _record_page_failure_kind(outcome.generated_pages)
        raise failed_exit("all_pages_failed")
    return outcome


def _selection(
    *,
    all_pages: bool,
    unwritten: bool,
    stale: bool,
    path_globs: tuple[str, ...],
    page_ids: tuple[str, ...],
    cascade: str | None,
    yes: bool,
) -> tuple[PageSelectionIntent, bool, str]:
    """The page selection, whether to ask for it interactively, and the cascade mode."""
    explicit = bool(all_pages or unwritten or stale or path_globs or page_ids)

    # Bare `generate` on a terminal shows the wiki state and writes the unwritten
    # concept pages. Piped / `--yes` / flagged runs skip straight to that default.
    # Not ``isatty()``, which Windows answers true for ``< NUL``: an agent's run
    # then asked the cascade question and failed on the empty read.
    interactive = not explicit and not yes and stdin_is_console()

    # An explicit pick pulls in the pages that summarize it (dependents); the
    # interactive path asks when it would change the outcome.
    cascade_mode = cascade if cascade is not None else "dependents"

    intent = _build_intent(
        all_pages=all_pages,
        unwritten=unwritten,
        stale=stale,
        paths=path_globs,
        page_ids=page_ids,
    )
    return intent, interactive, cascade_mode


def _generate_provider(
    provider_name: str | None,
    model: str | None,
    repo_path: Path,
    reasoning: str | None,
    *,
    dry_run: bool,
    yes: bool,
) -> Any:
    """Resolve (or, on a terminal, onboard) the provider and print the run's header."""
    explicit_provider = provider_name is not None
    if provider_name is None:
        provider_name = _signed_in_cli(repo_path)

    if dry_run:
        provider = _dry_run_provider(provider_name, model, repo_path, reasoning)
    else:
        # Provider is required since a model writes these pages. On a real terminal, a
        # missing one drops into init's provider + key prompt and persists the choice,
        # so a first `generate` onboards the same way init does instead of dying.
        # Onboarding needs a terminal on both ends: a terminal stdout (so the provider
        # table renders) and a tty stdin (so the answer can be read). The stdin check
        # keeps a background hook / CI / agent run from hanging even when it inherits a
        # FORCE_COLOR that makes console.is_terminal report True; those keep the clean
        # "No provider configured" error. Unlike the bare-run default, this fires
        # even with explicit page flags, so a keyless `generate --all` still onboards,
        # not just a bare `generate`.
        can_prompt_provider = console.is_terminal and stdin_is_console() and not yes
        provider = resolve_provider_or_prompt(
            provider_name, model, repo_path, reasoning=reasoning, interactive=can_prompt_provider
        )

    _record_provider(provider)
    console.print(f"[bold]repowise generate[/bold] {repo_path}")
    if provider is not None:
        source = "" if explicit_provider else _key_source(repo_path, provider.provider_name)
        console.print(
            f"Provider: [cyan]{provider_model(provider.provider_name, provider.model_name)}"
            f"[/cyan]{source}"
        )
    return provider


def _provider_check(provider: Any, reasoning: str, repo_path: Path) -> Callable[[], None]:
    """``init``'s one small call that fails the run when the key or model is refused."""

    def check() -> None:
        from repowise.cli.commands.init_cmd._provider import verify_provider

        verify_provider(provider, reasoning, repo_path)

    return check


def _generation_config(cfg: dict, concurrency: int, reasoning: str | None) -> Any:
    """The generation config a whole-repo ``generate`` run uses."""
    from repowise.core.generation import GenerationConfig

    return GenerationConfig.from_repo_config(
        cfg,
        max_concurrency=concurrency,
        language=cfg.get("language", "en"),
        reasoning=resolve_reasoning(reasoning, cfg),
        enable_onboarding=flag(cfg.get("enable_onboarding"), True),
        wiki_style=cfg.get("wiki_style", "comprehensive"),
        # A whole-repo selection, so the file-page cap chosen at init applies
        # here; without it this run would grow the file layer back.
        max_file_pages=resolve_max_file_pages(config=cfg),
    )


def _record_provider(provider: Any) -> None:
    """Report the provider id and its kind; the model name is not sent."""
    from repowise.core.providers.llm.specs import provider_kind

    name = getattr(provider, "provider_name", None)
    telemetry.add_command_outcome(
        provider_kind=provider_kind(name), **({"provider": name} if name else {})
    )


def _record_written(outcome: Any) -> None:
    """Report how the run ended and a bucket of the pages a model wrote."""
    planned = outcome.plan.generate_ids
    if not planned:
        # A decisions-only run writes no pages and still did its work.
        telemetry.add_command_outcome(outcome="generated", pages_written_bucket="0")
        return
    c = _account_for_plan(planned, outcome.generated_pages, outcome.swept_page_ids)
    if c["failed"] and not c["written"]:
        result = "failed"
    elif c["failed"] or c["not_produced"]:
        result = "partial"
    else:
        result = "generated"
    telemetry.add_command_outcome(
        outcome=result, pages_written_bucket=telemetry.bucket_count(c["written"])
    )


def _wrote_nothing_and_failed(outcome: Any) -> bool:
    planned = outcome.plan.generate_ids
    if not planned:
        return False
    c = _account_for_plan(planned, outcome.generated_pages, outcome.swept_page_ids)
    # A reused page is not written: a dead sign-in on a rerun still fails.
    return c["failed"] > 0 and c["written"] == 0


#: The provider failures a failed page can name (``ProviderIssueKind``).
_PAGE_FAILURE_KINDS = frozenset(
    {"auth", "rate_limit", "unreachable", "model_not_found", "not_found"}
)


def _record_page_failure_kind(pages: list[Any]) -> None:
    """Report which provider failure most failed pages share, as a fixed kind.

    ``all_pages_failed`` alone cannot say whether a key, a limit or the network
    stopped the run. A failure the hints do not recognise reads as ``other``.
    """
    from collections import Counter

    from repowise.core.generation.models import STUB_FALLBACK_ERROR, STUB_FALLBACK_HINT

    kinds: Counter[str] = Counter()
    for page in pages:
        meta = page.metadata or {}
        if STUB_FALLBACK_ERROR not in meta:
            continue
        kind = (meta.get(STUB_FALLBACK_HINT) or {}).get("kind")
        kinds[kind if kind in _PAGE_FAILURE_KINDS else "other"] += 1
    if kinds:
        telemetry.add_command_outcome(page_failure_kind=kinds.most_common(1)[0][0])


def _model_wrote_a_page(outcome: Any) -> bool:
    """Whether a model wrote any page this run; a reused or failed page is not one."""
    return _account_for_plan(set(), outcome.generated_pages, [])["written"] > 0


def _account_for_plan(
    planned_ids: set[str], generated_pages: list[Any], swept_ids: list[str]
) -> dict[str, int]:
    """Sort every planned page into exactly one outcome bucket."""
    from repowise.core.generation.models import STUB_FALLBACK_ERROR

    counts = {"written": 0, "unchanged": 0, "failed": 0}
    produced: set[str] = set()
    for page in generated_pages:
        produced.add(page.page_id)
        meta = page.metadata or {}
        if STUB_FALLBACK_ERROR in meta:
            counts["failed"] += 1
        elif meta.get("reused_from_prior_run"):
            counts["unchanged"] += 1
        else:
            counts["written"] += 1
    missing = planned_ids - produced
    counts["retired"] = len(missing & set(swept_ids))
    counts["not_produced"] = len(missing) - counts["retired"]
    return counts


def _print_page_line(cost_plans: Any, detail: str) -> None:
    """``Writing N pages <detail>.``, or nothing on a decisions-only run."""
    pages = sum(p.count for p in cost_plans)
    if pages:
        console.print(f"Writing [bold]{pages}[/bold] pages{detail}.")


def _print_unpriced_plan(cost_plans: Any, decisions: Any, repo_path: Path) -> None:
    """The keyless dry run: token counts for pages and decision lanes, no price."""
    from repowise.core.cost_estimator import estimate_cost

    est = estimate_cost(cost_plans, "none", "", repo_path=repo_path)
    tokens = est.estimated_input_tokens + est.estimated_output_tokens
    _print_page_line(cost_plans, f", about [bold]{tokens:,}[/bold] tokens")
    print_lane_estimate(decisions, None)
    console.print(
        "No model is configured, so there is no price; pass [cyan]--provider[/cyan] to price it."
    )


def _format_cost_summary(outcome: Any) -> str:
    """Format the final Cost line, surfacing unknown or partial pricing."""
    tokens = outcome.tokens
    cost_usd = outcome.cost_usd
    if getattr(outcome, "has_unknown_pricing", False):
        if cost_usd == 0.0:
            return f"Cost: [bold]price unknown[/bold] ({tokens:,} tokens)."
        return (
            f"Cost: [bold]${cost_usd:.3f}[/bold] "
            f"(partial, price unknown for some calls; {tokens:,} tokens)."
        )
    return f"Cost: [bold]${cost_usd:.3f}[/bold] ({tokens:,} tokens)."


def _report_outcome(outcome: Any, elapsed: float) -> None:
    """Report the pages, or only the cost on a decisions-only run."""
    if outcome.plan.generate_ids:
        _report_pages(outcome, elapsed)
    else:
        # The lane lines already said what the decisions-only run found.
        console.print(_format_cost_summary(outcome))


def _report_pages(outcome: Any, elapsed: float) -> None:
    """Print where every planned page went, the actual cost, and what is left."""
    planned = outcome.plan.generate_ids
    c = _account_for_plan(planned, outcome.generated_pages, outcome.swept_page_ids)
    done = c["written"] + c["unchanged"]
    unchanged = f" ({c['unchanged']} unchanged, no model call)" if c["unchanged"] else ""
    stale_note = f", {outcome.marked_stale} dependents marked stale" if outcome.marked_stale else ""
    console.print(
        f"[bold green]Generated {done} of {len(planned)} planned pages[/bold green]"
        f"{unchanged} in {elapsed:.1f}s{stale_note}."
    )
    rest = [
        f"{c['retired']} retired (merged into pages this run wrote)" if c["retired"] else "",
        f"{c['not_produced']} not produced (the code no longer yields them)"
        if c["not_produced"]
        else "",
        f"{c['failed']} failed (kept as a stub)" if c["failed"] else "",
    ]
    rest = [r for r in rest if r]
    if rest:
        console.print("  Not generated: " + ", ".join(rest) + ".")
    if c["failed"]:
        # A count alone hides the one fact that fixes it: a provider that is
        # not signed in fails every page with the same reason.
        from repowise.cli.commands.upgrade_flow import _stub_fallback_summary

        for reason in _stub_fallback_summary(outcome.generated_pages)[1][:3]:
            console.print(f"  [dim]· {escape(reason[:200])}[/dim]")
    console.print(_format_cost_summary(outcome))

    if outcome.remaining_template_pages:
        console.print(
            f"[yellow]{outcome.remaining_template_pages} page(s) still unwritten.[/yellow] "
            "Run [cyan]repowise generate --unwritten[/cyan] to write them."
        )
    else:
        console.print("Every concept page is now written.")
    # A planned page the code no longer yields stays stale however often it is
    # retried, so only the rest are pointed at `generate --stale`.
    stuck = outcome.stale_page_ids & (planned - {p.page_id for p in outcome.generated_pages})
    stuck -= set(outcome.swept_page_ids)
    retryable = len(outcome.stale_page_ids) - len(stuck)
    if retryable:
        console.print(
            f"[yellow]{retryable} page(s) still stale.[/yellow] "
            "Run [cyan]repowise generate --stale[/cyan] to regenerate them."
        )
    if stuck:
        console.print(
            f"[dim]{len(stuck)} stale page(s) were not produced this run; "
            "regenerating will not refresh them.[/dim]"
        )


def _announce_embedder(cfg: dict, repo_path: Path, provider: Any) -> tuple[str | None, bool]:
    """``(embedder, replaced_mock)`` for this run, after printing which one.

    A keyless init records `embedder: mock`, because that mode promises no
    spend and a hosted embedder is a real bill. The promise is void here: the
    user is already paying a model to write these pages. Honouring the pin
    would embed that paid prose as 8-dim SHA-256 hashes and leave semantic
    search as useless as it was before, with nothing in the output saying so.
    `update --full` has re-resolved here since it was written; `generate`
    never did. Same rule, same message.
    """
    embedder_name, stated, upgraded = model_run_embedder(
        cfg.get("embedder"), repo_path=repo_path, provider=getattr(provider, "provider_name", None)
    )
    console.print(f"Embedder: [cyan]{stated}[/cyan].")
    return embedder_name, upgraded


def _reembed_after_upgrade(repo_path: Path, embedder_name: str) -> None:
    """Re-embed the whole wiki after the embedder was upgraded off the mock.

    Switching vector width makes the vector store rebuild at the new width, so at
    this point the store holds only the pages this run happened to write. Every
    page it did not touch is out of semantic search, which is the exact failure
    this command's embedder fix exists to end — leaving the user a note to run
    `reindex` themselves just moves the failure one step later.

    So run it. It is the cheap half of the pipeline (embedding calls, no model)
    and it persists the resolved embedder to config.yaml on the way out, which
    is what keeps the next `update` from building a mock store against this
    table. Best-effort: the pages are written and committed either way, so an
    embedding failure is a degraded search index, not a failed generate.

    Nothing is persisted on failure. The pin is a claim about what wrote the
    table, and writing it after a run that wrote nothing makes it a false one.
    Leaving it as it was keeps the store guarded rather than trusted.
    """
    from .. import reindex_cmd

    console.print(f"\nRe-embedding the wiki with [cyan]{embedder_name}[/cyan] (no model calls)...")
    tail = "What the model wrote is saved. Run [cyan]repowise reindex[/cyan] to finish the search index."
    try:
        run_async(reindex_cmd._reindex(repo_path, embedder_name, 32))
    except click.Abort:
        # _reindex already printed the reason and its own fix; str(Abort) is
        # empty, so repeating it as "{exc}" would print a blank line instead.
        console.print(tail)
    except Exception as exc:
        console.print(f"[yellow]Re-embedding failed:[/yellow] {redact_secrets(str(exc))}\n{tail}")


def _write_state(
    repo_path: Path,
    state: dict,
    provider: Any,
    outcome: Any,
    *,
    embedder: str | None = None,
    config_before: tuple[str, dict[str, str]] | None = None,
) -> None:
    """Persist the post-run state: page count, provider, docs mode and scope.

    docs_mode flips to ``llm`` only once no template page remains: a partial
    upgrade leaves a mixed wiki, so it keeps its current mode rather than
    over-claiming that everything is written. A run in which the model wrote
    nothing leaves the recorded author alone, or removes it when no page has one.
    ``last_sync_commit`` stays: the run reuses the stored graph, so commits made
    since the last sync are still the next update's to bring in.
    *config_before* is the config's fingerprints ahead of this run: the provider
    recorded here wrote the pages already, so the next update owes nothing for it.
    """
    from repowise.core.index_scope import stamp_index_scope, withdraw_model_claim

    state["total_pages"] = outcome.total_pages
    lanes = getattr(outcome, "decision_lanes", None)
    if lanes is not None:
        set_pending_decision_lanes(state, lanes.still_pending)
    all_written = outcome.has_model_page and outcome.remaining_template_pages == 0
    flipped = all_written and resolve_docs_mode(state) != "llm"
    if not flipped and not _model_wrote_a_page(outcome):
        if not outcome.has_model_page:
            withdraw_model_claim(state, load_config(repo_path))
        save_state(repo_path, state)
        return
    if config_before is None:
        config_before = (config_fingerprint(repo_path), config_dependency_fingerprints(repo_path))
    state["provider"] = provider.provider_name
    state["model"] = provider.model_name
    if flipped:
        state.update(docs_mode_state_fields("llm"))
    # Saved whenever this provider wrote a page, not only once every page is
    # written: a partial run otherwise leaves its prose on disk and the MCP
    # server, which reads config.yaml, answering without a model.
    if not load_config(repo_path).get("provider") and (flipped or _model_wrote_a_page(outcome)):
        save_config_partial(
            repo_path,
            provider=provider.provider_name,
            model=provider.model_name,
        )
    state.setdefault("config_fingerprint", config_before[0])
    move_config_fingerprints(state, repo_path, config_before)
    provider_block = {
        "name": provider.provider_name,
        "model": provider.model_name,
        "model_cost_possible": True,
    }
    if embedder is not None:
        provider_block["embedder"] = embedder
    # The model upgrade this index was waiting on is what this run did; the
    # pages still unwritten are named by the report, not by a pending upgrade.
    stamp_index_scope(
        state,
        load_config(repo_path),
        content_provenance="model" if all_written else "mixed",
        provider=provider_block,
        upgrade={"status": "not_applicable", "retryable": False, "next_stage": None},
    )
    save_state(repo_path, state)
