"""Setup steps in the ``improve_signal`` tier: each shows when its fact is observed.

They read :class:`~..setup.SetupFacts`, which is gathered live, so a step
leaves the list the moment it is done, with no index update in between.
Every one carries the exact command that finishes it; the pass and the
per-row prompts run that command.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from repowise.core.analysis.next_call import ActionCommand
from repowise.core.evidence.runtime_setup import ERROR_KIND
from repowise.core.evidence.setup import (
    EVIDENCE_SETUP,
    SENTRY_BASE_URL_NOTE,
    SETUP_COMMAND,
    coverage_ingest_line,
)
from repowise.core.source_sync import sync_command

from ..model import RULE_RANK, Action, ActionDetail, RuleOutcome, WhyFact, fingerprint
from ..setup import (
    AGENT_CALLS_UNLOCK,
    NAMED_FILES,
    SYNCED_COMMITS_UNLOCK,
    FoundFile,
    SetupFacts,
)
from ._text import code, plural

SetupRule = Callable[[SetupFacts], RuleOutcome]

SYNC_COMMAND = "repowise hook install"
DISCOVER_COMMAND = "repowise decision discover"
SUGGESTED_COMMAND = "repowise config list --suggested"
REWRITE_COMMAND = "repowise hook rewrite install"

#: What each evidence format holds, in a row title.
_EVIDENCE_WORDS = {
    "pytest-benchmark": "benchmark results",
    "hyperfine": "benchmark results",
    "junit": "test timings",
}
_BENCHMARK_DIR = ".benchmarks/"


def _step(
    rule: str,
    *,
    title: str,
    impact: str,
    why: tuple[WhyFact, ...],
    surface: str,
    done_when: str,
    command: str,
    marks: tuple[object, ...],
    details: tuple[ActionDetail, ...] = (),
    commands: tuple[ActionCommand, ...] = (),
) -> RuleOutcome:
    action = _row(
        rule,
        title=title,
        impact=impact,
        why=why,
        surface=surface,
        done_when=done_when,
        command=command,
        marks=marks,
        details=details,
        commands=commands,
    )
    return RuleOutcome(action.rule, "evaluated", "", (action,))


def _row(
    rule: str,
    *,
    title: str,
    impact: str,
    why: tuple[WhyFact, ...],
    surface: str,
    done_when: str,
    command: str,
    marks: tuple[object, ...],
    details: tuple[ActionDetail, ...] = (),
    commands: tuple[ActionCommand, ...] = (),
    plugin: str | None = None,
    weight: float = 0.0,
) -> Action:
    """One setup row; *plugin* rows are one per catalog entry, so each keeps its own id."""
    return Action(
        rule=rule,  # type: ignore[arg-type]
        tier="improve_signal",
        horizons=("week", "quarter"),
        severity="low",
        title=title,
        impact=impact,
        why=why,
        target_kind="repo",
        target_path="",
        surface=surface,  # type: ignore[arg-type]
        effort="S",
        confidence="high",
        done_when=done_when,
        command=command,
        commands=commands,
        details=details,
        details_total=len(details),
        fingerprint=fingerprint(*marks),
        identity=f"plugin:{plugin}" if plugin else None,
        plugin=plugin,
        weight=weight,
    )


def _unknown(rule: str, facts: SetupFacts, key: str) -> RuleOutcome:
    return RuleOutcome(rule, "unavailable", facts.unavailable.get(key, "Could not be read here."))  # type: ignore[arg-type]


def _age(days: int) -> str:
    return "today" if days == 0 else plural(days, "day")


def sync_hook_missing(facts: SetupFacts) -> RuleOutcome:
    rule = "sync_hook_missing"
    if facts.sync_hook is None:
        return _unknown(rule, facts, "sync_hook")
    if facts.sync_hook:
        return RuleOutcome(rule, "evaluated", "The post-commit hook keeps the index in sync.")
    behind = facts.unsynced_commits
    why_list: list[WhyFact] = []
    if facts.sync_hook_shadowed:
        why_list.append(WhyFact("hook status", facts.sync_hook_shadowed))
    if behind is not None:
        why_list.append(WhyFact("commits since last sync", f"{behind:,}"))
    why = tuple(why_list)
    impact = (
        "A hook was installed in .git/hooks, but it is not the one git runs."
        if facts.sync_hook_shadowed
        else (
            "The index updates only when you run `repowise update`. The hook "
            "updates it after each commit."
        )
    )
    return _step(
        rule,
        title="Keep the index in sync on commit",
        impact=impact,
        why=why,
        surface="setup",
        done_when="The post-commit hook is installed.",
        command=SYNC_COMMAND,
        marks=("missing",),
    )


def coverage_found(facts: SetupFacts) -> RuleOutcome:
    rule = "coverage_found"
    if facts.coverage_ingested is None:
        return _unknown(rule, facts, "coverage")
    if facts.coverage_ingested:
        return RuleOutcome(rule, "evaluated", "A coverage report is ingested.")
    reports = facts.coverage_reports
    if not reports:
        return RuleOutcome(rule, "evaluated", "No coverage report on disk.")
    newest = min(r.age_days for r in reports)
    if len(reports) == 1:
        title = f"Add the coverage report at {code(reports[0].path)}"
        why = (WhyFact("report age", _age(newest)),)
    else:
        title = f"Add the {len(reports)} coverage reports found on disk"
        why = (WhyFact("reports found", str(len(reports))), WhyFact("newest", _age(newest)))
    # Past the named few, the bare command discovers and ingests every report.
    named = reports[:NAMED_FILES]
    command = (
        coverage_ingest_line(r.path for r in reports)
        if len(reports) <= NAMED_FILES
        else "repowise coverage add"
    )
    return _step(
        rule,
        title=title,
        impact=(
            "It is on disk but not read yet. With it, tested and untested code "
            "read as measured, not unknown."
        ),
        why=why,
        surface="coverage",
        done_when="A coverage report is ingested.",
        command=command,
        marks=tuple(r.path for r in reports),
        details=tuple(
            ActionDetail(r.path, reason=f"modified {_age(r.age_days)} ago") for r in named
        ),
    )


def evidence_found(facts: SetupFacts) -> RuleOutcome:
    rule = "evidence_found"
    if facts.runtime_stored is None:
        return _unknown(rule, facts, "runtime")
    files = () if facts.runtime_stored else facts.evidence_files
    if files:
        return _files_found(rule, files)
    if facts.runtime_stored:
        return RuleOutcome(rule, "evaluated", "Runtime evidence is ingested.")
    return RuleOutcome(rule, "evaluated", "No profile or benchmark file on disk.")


def _files_found(rule: str, files: tuple[FoundFile, ...]) -> RuleOutcome:
    """Profiles and benchmark results on disk, not ingested yet."""
    words = sorted({_EVIDENCE_WORDS.get(f.kind, "profile") for f in files})
    if all(f.path.startswith(_BENCHMARK_DIR) for f in files):
        title = f"Connect the benchmark results in {code(_BENCHMARK_DIR)}"
    elif len(files) == 1:
        title = f"Connect the {words[0]} at {code(files[0].path)}"
    else:
        title = f"Connect the {len(files)} profiles and benchmark files found on disk"
    return _step(
        rule,
        title=title,
        impact=("Performance can then rank slow paths by measured time, not only by code shape."),
        why=(WhyFact("found", ", ".join(sorted({f.kind for f in files}))),),
        surface="performance",
        done_when="A profile or benchmark run is ingested.",
        command=EVIDENCE_SETUP,
        marks=tuple(f.path for f in files),
        details=tuple(ActionDetail(f.path, reason=f.kind) for f in files),
        commands=_SETUP_CALL,
    )


#: The evidence steps' structured call: the plan, as JSON, whose ``next_call`` an agent runs.
_SETUP_CALL = (
    ActionCommand(
        "The exact collect and ingest steps for this repository, as a `next_call`",
        cli=SETUP_COMMAND,
    ),
)


def plugin_suggested(facts: SetupFacts) -> RuleOutcome:
    """One row per catalog entry the repository gives a reason for and has not
    connected, each at the first step it has left: install, settings, first sync."""
    rule = "plugin_suggested"
    rows = _suggested(facts)
    if rows is None:
        return _unknown(rule, facts, "plugins")
    if not rows:
        return RuleOutcome(
            rule, "evaluated", "No plugin this repository gives a reason for is left."
        )
    # Rows tie on priority, so the weight keeps them in catalog order once ranked.
    actions = tuple(_plugin_row(rule, row, len(rows) - i) for i, row in enumerate(rows))
    return RuleOutcome(rule, "evaluated", "", actions)


def _suggested(facts: SetupFacts) -> list[Any] | None:
    """The catalog rows a step is shown for, in catalog order; None when unread.

    An error tracker's row leaves once any production error run is stored, as
    it always has, and only one is offered: Sentry, whose plugin syncs every
    window, over OpenTelemetry.
    """
    if facts.plugins is None:
        return None
    rows = [r for r in facts.plugins if r.state not in ("synced", "not_applicable")]
    if facts.errors_stored:
        rows = [r for r in rows if ERROR_KIND not in r.entry.kinds]
    # Sentry's signal, whatever its state: one tracker is offered, never the other.
    if any(r.entry.id == "sentry" for r in facts.plugins):
        rows = [r for r in rows if r.entry.id != "opentelemetry"]
    return rows


def _plugin_row(rule: str, row: Any, weight: float) -> Action:
    item = row.entry
    errors = ERROR_KIND in item.kinds
    title = f"Connect production errors from {item.title}" if errors else f"Connect {item.title}"
    steps = _plugin_steps(row)
    payoff = item.unlocks[0].lower() + item.unlocks[1:]
    impact = f"Found {row.signal.evidence}. Connected, {payoff} {_state_line(row)}"
    return _row(
        rule,
        title=title,
        impact=impact.rstrip(),
        why=(WhyFact("found", row.signal.evidence),),
        surface="performance" if errors else "setup",
        done_when=(
            "A production error run is stored."
            if errors
            else f"`{item.verify}` has stored a first sync."
        ),
        command=EVIDENCE_SETUP if item.id == "opentelemetry" else steps[0].cli or item.verify,
        marks=(item.id, row.state, *(m["key"] for m in row.missing)),
        commands=steps,
        plugin=item.id,
        weight=weight,
    )


def _state_line(row: Any) -> str:
    """What is left, in a sentence or two, the secret and Sentry's region named."""
    item = row.entry
    if item.id == "opentelemetry":
        return "Add the Collector's file exporter, then store the file it writes."
    if row.state == "not_loaded":
        return f"{item.package} is installed but did not load, and `repowise plugins` says why."
    if row.state == "not_synced":
        return "It is set up, and the first sync stores what it reads."
    line = _settings_line(row)
    if item.id == "sentry":
        line += f" {SENTRY_BASE_URL_NOTE}"
    return line


def _settings_line(row: Any) -> str:
    """Install, or the settings still missing, each named once; a secret is the person's."""
    from repowise.core.plugins.catalog import missing_settings

    item = row.entry
    missing = missing_settings(row)
    plain = ", ".join(m["key"] for m in missing if not m["secret"])
    secrets = ", ".join(m["key"] for m in missing if m["secret"])
    installing = row.state == "not_installed" and bool(item.package)
    if installing:
        line = f"Install {item.package} where repowise runs, then give it its settings."
    else:
        line = f"It still needs {plain}." if plain else ""
    if not secrets:
        return line
    # Named once: before install as the setting it asks for, after it as what is left.
    who = (
        f"{secrets} is a secret"
        if installing
        else f"It {'also' if plain else 'still'} needs {secrets}, a secret"
    )
    return (
        f"{line} {who} only the person has, so they save it "
        "themselves with `repowise config set-secret` in their own terminal."
    ).lstrip()


def _plugin_steps(row: Any) -> tuple[ActionCommand, ...]:
    """The steps left for *row*, in order, each a command: install, settings
    (the ones the person must ask for last), then the first sync."""
    item = row.entry
    if item.id == "opentelemetry":
        # No source runs it: the Collector writes a file `evidence add` reads,
        # and the plan's `errors` call carries the exporter's config.
        return (
            ActionCommand(
                "The Collector exporter and the line that stores what it writes, under `errors`",
                cli=SETUP_COMMAND,
            ),
        )
    from repowise.core.plugins.catalog import row_steps

    return tuple(ActionCommand(st["purpose"], cli=st["command"]) for st in row_steps(row))


def sources_unsynced(facts: SetupFacts) -> RuleOutcome:
    rule = "sources_unsynced"
    names = facts.unsynced_sources
    if names is None:
        return _unknown(rule, facts, "sources")
    # A source a plugin row already walks to its first sync is not listed twice.
    covered = {r.entry.id for r in _suggested(facts) or ()}
    names = tuple(n for n in names if n not in covered)
    if not names:
        return RuleOutcome(rule, "evaluated", "Every configured plugin source has synced.")
    title = (
        f"Sync the {code(names[0])} source"
        if len(names) == 1
        else f"Sync the {len(names)} plugin sources that are set up"
    )
    return _step(
        rule,
        title=title,
        impact=(
            "It is configured but has never synced. Run the sync, then "
            "`repowise update` to count what it found; later updates sync it "
            "on their own."
        ),
        why=(WhyFact("sources", ", ".join(names)),),
        surface="setup",
        done_when="Each configured source has synced once.",
        command=sync_command(),
        marks=names,
    )


def decisions_unchecked(facts: SetupFacts) -> RuleOutcome:
    rule = "decisions_unchecked"
    count = facts.background_records
    if count is None:
        return _unknown(rule, facts, "decisions")
    if count == 0:
        return RuleOutcome(rule, "evaluated", "No background record waits to be checked.")
    seen = facts.ran.get(rule)
    if isinstance(seen, int) and count <= seen:
        # The pass cannot see "left as background", so it is done once
        # `decision discover` ran, until more records are mined than it saw.
        return RuleOutcome(rule, "evaluated", "Checked once `decision discover` ran.")
    return _step(
        rule,
        title=f"Check {plural(count, 'background record')} on the busiest files",
        impact=(
            "Repowise mined them from history. None is in force yet, so no agent "
            "hears about them when it edits that code."
        ),
        why=(WhyFact("background records", f"{count:,}"),),
        surface="decisions",
        done_when="Each record is put in force, dismissed or left as background.",
        command=DISCOVER_COMMAND,
        marks=(count,),
    )


def docs_model_ready(facts: SetupFacts) -> RuleOutcome:
    rule = "docs_model_ready"
    if facts.model_source is None:
        return RuleOutcome(
            rule,
            "evaluated",
            "A model writes the docs, or no key, local model or signed-in agent CLI is set up.",
        )
    provider, source, command = facts.model_source
    return _step(
        rule,
        title="Write the docs with a model",
        impact=(
            "Docs and answers are built from the index today. A model adds how and "
            "why to each page. It sends code to the model and may cost money, so ask first."
        ),
        why=(WhyFact("model found", source),),
        surface="setup",
        done_when="A model has written the docs.",
        command=command,
        marks=(provider,),
    )


def provider_missing(facts: SetupFacts) -> RuleOutcome:
    rule = "provider_missing"
    if facts.free_route is None:
        return RuleOutcome(
            rule, "evaluated", "A provider is configured, or no signed-in agent CLI was found."
        )
    provider, cli_name, quota_note = facts.free_route
    return _step(
        rule,
        title=f"Enable written answers with {cli_name}",
        impact=(
            f"Answers are code-only until a provider is set. Configuring {cli_name} "
            f"{quota_note}, and sends code to the model, so ask first."
        ),
        why=(WhyFact("agent CLI found", quota_note),),
        surface="setup",
        done_when="A model provider is configured.",
        command=f"repowise config set provider {provider}",
        marks=(provider,),
    )


#: Where the providers ``config set provider`` accepts are listed, with where each key goes.
PROVIDER_LIST_COMMAND = "repowise config explain provider"


def provider_unkeyed(facts: SetupFacts) -> RuleOutcome:
    """A provider is named in config, but no API key is set for it."""
    rule = "provider_unkeyed"
    provider = facts.provider_unkeyed
    if provider is None:
        return RuleOutcome(
            rule, "evaluated", "No provider is configured, or its key is set."
        )
    return _step(
        rule,
        title=f"Add a key for {provider}",
        impact=(
            f"Provider `{provider}` is set in config, but no API key is found for it, "
            "so answers cannot call the model. Adding a key may cost money, so ask first."
        ),
        why=(WhyFact("configured provider", f"{provider} (no key found)"),),
        surface="setup",
        done_when=f"An API key for {provider} is set.",
        command=PROVIDER_LIST_COMMAND,
        marks=(provider,),
    )


def provider_none(facts: SetupFacts) -> RuleOutcome:
    """Nothing here can write an answer: no provider, key, local model or signed-in agent CLI.

    The two rows above it cover a model that is found; this one is the rest, so
    the three never show together.
    """
    rule = "provider_none"
    if not facts.provider_none:
        return RuleOutcome(
            rule, "evaluated", "A provider is configured, or a key, local model or agent CLI is found."
        )
    return _step(
        rule,
        title="Answers that explain how and why",
        impact=(
            "With a model, get_answer explains how and why, not only which files match. "
            "It needs a model key or a local model, and a key may cost money, so ask first."
        ),
        why=(WhyFact("model found", "none (no key, local model or signed-in agent CLI)"),),
        surface="setup",
        done_when="A model provider is configured.",
        command="repowise config set provider <provider>",
        marks=("none",),
        commands=(
            ActionCommand(
                "The providers it accepts (anthropic, openai, gemini, ollama and others)",
                cli=PROVIDER_LIST_COMMAND,
            ),
        ),
    )


def settings_suggested(facts: SetupFacts) -> RuleOutcome:
    rule = "settings_suggested"
    if facts.synced_commits is None:
        return _unknown(rule, facts, "history")
    if facts.synced_commits < SYNCED_COMMITS_UNLOCK:
        return RuleOutcome(
            rule,
            "not_applicable",
            f"Suggested after {SYNCED_COMMITS_UNLOCK} synced commits.",
        )
    keys = facts.suggested_settings
    if keys is None:
        return _unknown(rule, facts, "settings")
    if not keys:
        return RuleOutcome(rule, "evaluated", "No setting is suggested for this repository.")
    seen = facts.ran.get(rule)
    if isinstance(seen, list) and set(keys) <= set(seen):
        # "Left as it is" leaves no trace, so the listing counts as the review
        # until a setting it did not show is suggested.
        return RuleOutcome(rule, "evaluated", "Reviewed once `config list --suggested` ran.")
    return _step(
        rule,
        title=f"Review {plural(len(keys), 'setting')} that fit{'s' if len(keys) == 1 else ''} this repository",
        impact="Picked from the settings registry for this repository's languages, size and history.",
        why=(WhyFact("settings", ", ".join(keys[:3]) + (", …" if len(keys) > 3 else "")),),
        surface="setup",
        done_when="Each suggested setting is set or left as it is.",
        command=SUGGESTED_COMMAND,
        marks=tuple(sorted(keys)),
    )


def _claude_code_unlocked(rule: str, facts: SetupFacts) -> RuleOutcome | None:
    if facts.claude_code_calls < AGENT_CALLS_UNLOCK:
        return RuleOutcome(
            rule,  # type: ignore[arg-type]
            "not_applicable",
            f"Suggested after {AGENT_CALLS_UNLOCK} Claude Code calls to this index.",
        )
    return None


def always_load_suggested(facts: SetupFacts) -> RuleOutcome:
    from repowise.core.settings import registry
    from repowise.core.settings.views import set_command

    rule = "always_load_suggested"
    locked = _claude_code_unlocked(rule, facts)
    if locked is not None:
        return locked
    if facts.always_load is None:
        return _unknown(rule, facts, "settings")
    if facts.always_load:
        return RuleOutcome(rule, "evaluated", "The read tools already load up front.")
    setting = registry.get("mcp.always_load")
    return _step(
        rule,
        title="Load the four read tools up front",
        impact=(
            "Claude Code then loads get_answer, get_context, search_codebase and "
            "get_symbol at session start, so its first lookup skips a tool-loading "
            f"turn. Costs {setting.cost_note}. Restart Claude Code after."
        ),
        why=(WhyFact("Claude Code calls", f"{facts.claude_code_calls:,}"),),
        surface="setup",
        done_when="`mcp.always_load` is on.",
        command=set_command(setting.key, True),
        marks=("off",),
    )


def distill_suggested(facts: SetupFacts) -> RuleOutcome:
    rule = "distill_suggested"
    locked = _claude_code_unlocked(rule, facts)
    if locked is not None:
        return locked
    if facts.rewrite_hook:
        return RuleOutcome(rule, "evaluated", "Command output already goes through distill.")
    if facts.distill_declined:
        return RuleOutcome(rule, "evaluated", "Distill is turned off in this repository's config.")
    if facts.rewrite_hook is None:
        return _unknown(rule, facts, "rewrite_hook")
    return _step(
        rule,
        title="Shorten command output with distill",
        impact=(
            "Claude Code then reads test, build and git output through distill, so "
            "long logs cost fewer tokens."
        ),
        why=(WhyFact("Claude Code calls", f"{facts.claude_code_calls:,}"),),
        surface="setup",
        done_when="The rewrite hook is installed.",
        command=REWRITE_COMMAND,
        marks=("off",),
    )


#: In ladder order, as ``model.ACTION_RULES`` lists them.
SETUP_RULES: tuple[SetupRule, ...] = tuple(
    sorted(
        (
            sync_hook_missing,
            docs_model_ready,
            provider_missing,
            provider_unkeyed,
            provider_none,
            coverage_found,
            evidence_found,
            plugin_suggested,
            sources_unsynced,
            settings_suggested,
            always_load_suggested,
            distill_suggested,
            decisions_unchecked,
        ),
        key=lambda rule: RULE_RANK[rule.__name__],
    )
)

#: A stored rule a live step replaces when the step fires: a found report is
#: the better "add a report", found profiles the better "connect evidence".
SUPERSEDES: dict[str, tuple[str, ...]] = {
    "coverage_found": ("coverage_missing",),
    "evidence_found": ("runtime_missing",),
}
