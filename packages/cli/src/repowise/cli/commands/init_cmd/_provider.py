"""Provider stage of ``repowise init``: which model, if any, this run calls."""

from __future__ import annotations

from typing import Any

import click
from rich.markup import escape

from repowise.cli._stdio import stdin_is_console
from repowise.cli.errors import reasoned_error
from repowise.cli.helpers import (
    console,
    load_state,
    resolve_explicit_provider_or_prompt,
    run_async,
    unchosen_provider,
    unused_key_note,
)
from repowise.cli.providers import resolve_embedder_choice, template_run_embedder
from repowise.cli.ui import MODEL, OK, VALUE, WARN
from repowise.cli.ui.glyphs import glyph
from repowise.cli.ui.mascot import owl_status
from repowise.cli.ui.mode_names import BUILT_FROM_CODE, INDEX_ONLY, model_name, written_by
from repowise.cli.ui.plan_screen import ALREADY_INDEXED
from repowise.core.index_scope import FAST_TO_FULL_COMMAND, MODEL_COMMAND
from repowise.core.redaction import redact_secrets

from ._options import InitRun


def _print_header(run: InitRun, mode: str) -> None:
    console.print(f"[bold]repowise init[/bold] · {mode} · {run.repo_path}")
    if run.already_indexed:
        console.print(ALREADY_INDEXED)


def announce_index_only(run: InitRun) -> None:
    """Tell the user what a run without a model builds.

    An interactive run already showed it on the plan screen, so nothing is
    printed after it.
    """
    fast = run.opts.run_mode == "fast"
    if not run.is_interactive:
        mode = INDEX_ONLY if fast else BUILT_FROM_CODE
        _print_header(run, mode)
        if fast:
            console.print(
                "Indexing the graph and git history [dim](no documentation, no spend).[/dim]"
            )
        else:
            console.print("Building documentation from code [dim](no model, no spend).[/dim]")


def _without_model(run: InitRun) -> tuple[str, str]:
    """What a run no model writes does with the documentation, and the command that writes it."""
    if run.go_on_without_model():
        return "documentation kept as written", "repowise update"
    return BUILT_FROM_CODE, MODEL_COMMAND


def _leave_found_key(run: InitRun, provider: str) -> None:
    """Go on without the model *provider*'s key could reach: nobody chose it."""
    run.no_provider = True
    run.unused_provider = provider
    mode, command = _without_model(run)
    _print_header(run, mode)
    console.print(f"  {unused_key_note(provider, run.repo_path, command)}", soft_wrap=True)


def _resolve_or_fall_back(run: InitRun) -> None:
    """Resolve the docs provider, or fall back to the template wiki when none is set.

    An explicit provider may onboard its missing key (and, for the
    OpenAI-compatible adapter, its endpoint) here when stdin is a real
    terminal. Auto-detection and scripted runs remain non-interactive: a --yes
    run with no key lands in the template wiki rather than in a question or a
    crash. So does a run that only found a key: the plan screen is where a
    person picks a model, and every run that reaches here without a pick, a
    flag or a saved provider had nobody to ask.
    """
    opts = run.opts
    if not opts.asked_for_model:
        found = unchosen_provider(run.repo_path, opts.provider_name, opts.model)
        if found is not None:
            _leave_found_key(run, found)
            return
    try:
        run.provider = resolve_explicit_provider_or_prompt(
            opts.provider_name,
            opts.model,
            run.repo_path,
            interactive=stdin_is_console() and not opts.yes and not opts.index_only,
            save_key=opts.save_key,
        )
    except click.ClickException as exc:
        # Nothing configured anywhere. Workspace init, workspace update and the
        # OSS server all render a template wiki here rather than refusing to
        # run (#999). An explicitly named --provider is a different question:
        # the user asked for it by name, so the failure is the real answer.
        if opts.provider_name is not None:
            raise
        run.no_provider = True
        mode, command = _without_model(run)
        if not run.is_interactive:
            _print_header(run, mode)
        instead = (
            "The documentation a model already wrote stays as it is."
            if run.keep_written_docs
            else "Building documentation from code instead (no key, no spend)."
        )
        console.print(
            f"[{WARN}]No model configured.[/] {instead}\n"
            f"[dim]Set a key (or pass --provider) and run [bold]{command}"
            "[/bold] to have a model write it.[/dim]"
        )
        # A provider that was configured but could not be built is a different
        # problem from none being configured, and the message above would send
        # the user to set a key they have already set. That includes an
        # endpoint in config.yaml nobody here confirmed: the reason says how.
        if getattr(exc, "reason", None) == "provider_setup_failed" or getattr(exc, "extra", None):
            console.print(f"  [dim]{escape(redact_secrets(str(exc)))}[/dim]", soft_wrap=True)


def note_subscription_cli(run: InitRun) -> None:
    """Name a logged-in Claude Code / Codex / OpenCode on a run no model writes.

    Never switches the run to it: a subscription is spent only when asked for
    with --provider. Interactive runs got the picker instead, and a configured
    provider is already a choice.
    """
    if not _wants_subscription_note(run):
        return
    from repowise.cli.ui.subscription import logged_in_agent_providers, subscription_note

    offered = {n: auth for n, auth in logged_in_agent_providers().items() if auth.offer}
    if not offered:
        return
    # An Index only run has no pages for generate to write yet.
    command = FAST_TO_FULL_COMMAND if run.opts.run_mode == "fast" else MODEL_COMMAND
    note = subscription_note(tuple(offered), command, next(iter(offered.values())))
    if note:
        console.print(f"  [dim]{note}[/dim]")


def _wants_subscription_note(run: InitRun) -> bool:
    """A scripted run nobody picked a provider for, and no model writes.

    Not when a found key was already named: one way to add a model is enough.
    """
    if run.unused_provider is not None:
        return False
    chosen = run.is_interactive or run.opts.provider_name or run.config.get("provider")
    return not chosen and bool(run.opts.index_only or run.no_provider)


def _print_provider_summary(run: InitRun) -> None:
    provider = run.provider
    if not run.is_interactive and not run.no_provider:
        mode = written_by(
            model_name(provider.provider_name, provider.model_name) if provider else None
        )
        _print_header(run, mode)
    if provider is not None:
        shown = model_name(provider.provider_name, provider.model_name)
        console.print(
            f"  Provider: [{VALUE}]{provider.provider_name}[/] / Model: [{MODEL}]{shown}[/]"
        )
    console.print(f"  Embedder: [{VALUE}]{_stated_embedder(run)}[/]")
    if run.language != "en":
        console.print(f"  Language: [{VALUE}]{run.language}[/]")
    if run.resolved_reasoning != "auto":
        console.print(f"  Reasoning: [{VALUE}]{run.resolved_reasoning}[/]")


def _stated_embedder(run: InitRun) -> str:
    """The embedder this run will use and why, e.g. ``gemini (GEMINI_API_KEY is set)``."""
    name, reason = run.embedder_name_resolved, run.embedder_reason
    if run.provider is None:
        # The template wiki keeps a free run free; the generation phase says so.
        keyless = template_run_embedder(name, run.embedder_was_requested)
        if keyless != name:
            name, reason = keyless, "keyless run"
    if name == "mock":
        return f"mock ({reason}, semantic search off)"
    from repowise.cli.providers.embedders import embedder_label

    return f"{embedder_label(name, run.repo_path)} ({reason})"


def verify_provider(provider: Any, reasoning: str, repo_path: Any = None) -> None:
    """One tiny generate call, so a bad key fails before the run does any work."""
    from repowise.core.providers.llm.base import ProviderError
    from repowise.core.providers.llm.error_hints import describe_provider_error

    with owl_status(console, f"  Verifying provider connection{glyph('ellipsis')}"):
        try:
            run_async(
                provider.generate(
                    "You are a test.",
                    "Reply with OK.",
                    max_tokens=50,
                    reasoning=reasoning,
                )
            )
        except Exception as exc:
            # An SDK's connection error is not a ProviderError; anything else is a bug.
            hint = describe_provider_error(exc)
            if hint is None and not isinstance(exc, ProviderError):
                raise
            from repowise.cli.hints import maybe_hint

            maybe_hint("provider_fail")
            unreachable = hint is not None and hint.kind == "unreachable"
            raise reasoned_error(
                f"Provider validation failed: {hint.message if unreachable else exc}\n"
                f"{_validation_fix(getattr(provider, 'provider_name', ''), repo_path)}",
                reason="provider_validation_failed",
            ) from exc
    console.print(f"  [{OK}]{glyph('ok')}[/] Provider connection verified")


def _validation_fix(provider_name: str, repo_path: Any) -> str:
    """The ways past a provider that failed its check, starting where its key came from."""
    from repowise.core.docs_mode import resolve_docs_mode
    from repowise.core.providers.llm.resolve import resolve_api_key

    try:
        _key, source = resolve_api_key(provider_name, repo_path)
    except Exception:  # the fix line must never replace the real error
        source = None
    way_round = "another provider with --provider"
    if repo_path is not None and resolve_docs_mode(load_state(repo_path)) != "none":
        way_round += ". The documentation this repo already has is unchanged."
    else:
        way_round += (
            ", or run `repowise init --no-prose` "
            "to build the documentation from code with no model."
        )
    if source:
        return (
            f"The {provider_name} key was read from {source}: check it there, or choose {way_round}"
        )
    return f"Choose {way_round}"


def resolve_docs_provider(run: InitRun) -> None:
    """Provider stage of a docs run: resolve, report and verify the model."""
    _resolve_or_fall_back(run)
    # Provider resolution may have just set the API key in os.environ.
    # Re-resolve the embedder so the display and the embed path honor the key
    # the user just pasted, rather than the pre-prompt "mock" fallback.
    run.embedder_name_resolved, run.embedder_reason = resolve_embedder_choice(
        run.opts.embedder_name,
        repo_path=run.repo_path,
        provider=getattr(run.provider, "provider_name", None),
    )
    _print_provider_summary(run)
    # Nothing to verify when no model is called: no provider, or a dry run.
    if run.provider is not None and not run.opts.dry_run:
        verify_provider(run.provider, run.resolved_reasoning, run.repo_path)
