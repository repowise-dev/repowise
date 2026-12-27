"""A CLI failure that says why, not just that.

``ClickException`` carries a message and nothing else, so the outcome recorded
for a failed command was the class name alone. 1,612 installs a month die on a
bare ``ClickException`` in ``init`` and the reason is not recoverable after the
fact: a bad path, a cost gate with no terminal to confirm on and a hand-edited
editor config that will not parse are indistinguishable.

Two decisions here, both about not disturbing what is already being measured.

The reason travels *on the exception* rather than being stashed beside it. A
raise site that records into the invocation's outcome and then raises reports a
failure the command may never have: ``init`` catches the no-provider exception
and renders a template wiki instead, so the run succeeds while the outcome still
claims it failed for want of a provider. Attaching it to the exception means only
the one that actually terminates the command is ever recorded, which is what the
root group does with it.

And it is an attribute on a plain ``ClickException``, not a subclass. The outcome
records ``type(exc).__name__``, so a subclass would silently split the very
histogram this exists to make readable - converted sites in one bucket,
unconverted ones in another, with the before-and-after no longer comparable.
"""

from __future__ import annotations

from typing import TypeVar

import click

_E = TypeVar("_E", bound=BaseException)


#: Every ``failure_reason`` a command can end with, slug to one-line meaning.
#:
#: The CLI twin of the MCP ``ERROR_REASONS``: where a condition is the same on
#: both sides the slug is the same. Every MCP reason is here too: the commands
#: that run an MCP tool in process (``ask``, ``context``, ``symbol``, ``why``,
#: ``search``, ``risk <file>``) end with the reason the tool noted.
#: A guard test fails when a literal reason passed to :func:`reasoned_error` or
#: :func:`failed_exit`, a refusal code, or a class-level ``reason`` is missing
#: here. Some are built at run time and not listed one by one: a refused or
#: missing option names itself (``invalid_<param>``, ``missing_<param>``, see the
#: root group) and a decision verb's own refusal of an id is ``<verb>_refused``.
#: ``docs/reference/TELEMETRY.md`` lists every code; a test keeps the two equal.
FAILURE_REASONS: dict[str, str] = {
    # Shared with the MCP error reasons.
    "no_index": "No Repowise index here yet.",
    "no_provider": "The step needs an LLM provider and none is configured.",
    "git_unavailable": "git is missing or the folder is not a git checkout.",
    "invalid_args": "The arguments given cannot be used together or are malformed.",
    "index_behind": "The index is older than the code it is asked about.",
    "not_found": "The thing named (a ref, an id) does not exist here.",
    "internal": "The tool failed unexpectedly while answering.",
    "no_repository": "The path the tool serves is not inside a git repository.",
    "timeout": "A bounded git read ran out of time.",
    "server_stale": "The installed package changed while running or is half-installed.",
    "tool_error": "The tool answered with an error and noted no reason for it.",
    # Index and store.
    "stale_index": "The index is too far behind the checkout to answer.",
    "store_unreadable": "The index store exists but could not be read.",
    "index_unreadable": "The index could not be read for this question.",
    "store_open_failed": "The index store could not be created or opened.",
    "db_url_unreachable": "The database REPOWISE_DB_URL names is unreachable.",
    "workspace_default_failed": "The workspace's default repo store could not open.",
    "missing_dependency": "A module the command needs is missing from the install, or a PYTHONPATH folder hides it.",
    "home_folder": "The path is the home folder, which cannot hold an index.",
    "invalid_path": "The path given does not exist or is not a folder.",
    "no_source_files": "The folder has no source files to index.",
    "unlistable_folder": "A folder the index covers could not be listed, so the run stopped.",
    "not_a_git_repository": "The folder is not a git repository.",
    # Providers and embedders.
    "no_provider_configured": "No LLM provider is configured for a step that needs one.",
    "provider_extra_missing": "The provider's Python package is not installed.",
    "provider_setup_failed": "The provider could not be built from its settings.",
    "provider_validation_failed": "The provider refused the key or model.",
    "invalid_reasoning": "The reasoning mode named is not a known one.",
    "unsupported_reasoning": "The provider does not support the reasoning mode named.",
    "no_embedder": "No embedder is configured or detectable.",
    "embedder_unavailable": "The embedder named could not start (key or package missing).",
    "embedder_failed": "The embedder failed on consecutive batches, so the run stopped.",
    "embed_failed": "Embedding failed for every item, so nothing was stored.",
    "mock_would_replace_store": "Test vectors would replace a store a real embedder built.",
    "no_real_embedder": "The step needs a real embedder, not the mock.",
    "no_vector_store": "The step needs a vector store and there is none.",
    # init and update.
    "cost_gate_no_tty": "The run would spend money and there is no terminal to confirm.",
    "wiki_overwrite_unconfirmed": "Replacing model-written pages needs --yes.",
    "seed_from_is_target": "--seed-from names the folder being indexed.",
    "no_sync_base": "update has no recorded commit to update from.",
    "missing_sync_base": "The recorded commit to update from is gone from git.",
    "prune_held": "A refused deleted-file prune holds the sync pointers until it is reconciled.",
    "git_diff_failed": "git could not diff the recorded commit against HEAD.",
    "full_needs_one_repo": "--full runs on one repo, not a workspace.",
    "full_catch_up_json_progress": "--progress json is not supported by this --full run.",
    "defer_docs_needs_index_only": "--defer-docs needs an index-only repo.",
    "defer_docs_needs_one_repo": "--defer-docs runs on one repo, not a workspace.",
    "refresh_git_conflicts_with_full": "--refresh-git and --full cannot be combined.",
    "refresh_git_needs_deferred_index": "--refresh-git needs an index whose git pass was deferred.",
    "refresh_git_needs_one_repo": "--refresh-git runs on one repo, not a workspace.",
    "invalid_render_budget": "--render-budget takes a positive count and not --full or --defer-docs.",
    "render_budget_needs_one_repo": "--render-budget runs on one repo, not a workspace.",
    "render_budget_needs_template_wiki": "--render-budget needs a deterministic wiki without --defer-docs.",
    "update_running": "An update is running on this repo and holds its write lock.",
    "decision_vectors_unsettled": "An interrupted decision rekey could not be settled, so the command stopped before its own writes.",
    "prompt_no_tty": "A question needs an answer and there is no terminal to give it.",
    "structural_page": "--page names a page built from code, which generate does not write.",
    "all_pages_failed": "Every page the model was asked for failed, so none was written.",
    # sources sync --source.
    "source_not_configured": "The source named by --source lacks a setting it needs.",
    "source_refused": "The source's far side refused a value its settings hold.",
    "source_unavailable": "The source's far side could not be reached.",
    "source_failed": "The source's sync raised an error.",
    "source_not_stored": "The source named by --source ended without storing.",
    # serve.
    "bad_host": "--host names an address this machine cannot bind.",
    "bind_failed": "The API server could not bind its host and port.",
    "port_in_use": "The port was taken before the API server could bind it.",
    "startup_failed": "The API server failed to start.",
    "uvicorn_missing": "uvicorn, which serve needs, is not installed.",
    # Editor and agent files.
    "editor_config_malformed": "An editor config file does not parse.",
    "editor_config_unmergeable": "An editor config cannot take the Repowise entry safely.",
    "editor_config_unreadable": "An editor config file could not be read.",
    # Settings.
    "unknown_setting": "No setting has the key named.",
    "config_unreadable": "A config file does not parse.",
    "env_only": "The setting can only be set through its environment variable.",
    "invalid_value": "The value is not one the setting accepts.",
    "not_a_repo_secret": "config set-secret was given a variable that is not a plugin secret or provider key.",
    "not_a_variable_name": "config set-secret was given something other than a variable name.",
    "needs_human": "The next step is a person's (typing a secret, running an install), so the command hands it over.",
    "env_tracked": "Git tracks .repowise/.env, so a secret saved there would be committed.",
    "unreadable_value": "The value holds a line break or ' #' that .repowise/.env would cut short.",
    "env_unwritable": "The .repowise/.env file could not be read or written.",
    # Workspaces.
    "workspace_not_found": "No workspace at or above the folder.",
    "no_system_graph": "The workspace has no cross-repo graph yet.",
    "unknown_alias": "No repo in the workspace has the alias named.",
    "alias_exists": "A repo in the workspace already has that alias.",
    "no_default_repo": "The workspace names no default repo and no --repo was given.",
    # Decisions.
    "decision_not_found": "No decision has the id named.",
    "ambiguous_id": "The id prefix matches more than one decision, finding or dismissal.",
    "already_accepted": "The decision is already in force.",
    "acceptance_refused": "The decision lacks what acceptance requires.",
    "supersede_refused": "The successor named cannot replace the decision.",
    "decisions_refused": "More than one id was refused, for different reasons.",
    "no_decision_ids": "No decision id was named.",
    "agent_cannot_force": "--force is a person's call, so an agent cannot pass it.",
    "decision_store_busy": "The index could not be used, usually while an update runs.",
    "push_incomplete": "Some decisions were refused or not sent to repowise.dev.",
    "manifest_conflict": "decisions.yaml and the store disagree.",
    "manifest_unreadable": "decisions.yaml could not be read.",
    "no_snapshot": "No decision snapshot to push or pull.",
    "pull_failed": "Pulling decisions from repowise.dev failed.",
    "read_only": "Decisions only come down for this repo; nothing is pushed.",
    "decisions_off": "Decision capture is off for this repo.",
    "sync_off": "Decision sync is off for this repo.",
    "offline": "REPOWISE_OFFLINE is set, so nothing goes over the network.",
    "not_github": "The repo has no GitHub origin to sync with.",
    "bundle_incomplete": "A part of the offline bundle could not be staged.",
    "signed_out": "Not signed in to repowise.dev.",
    # Health, read commands and evaluations.
    "plan_not_found": "No refactoring plan has the id named.",
    "no_refactoring_analysis": "The index has no refactoring analysis yet.",
    "no_health_analysis": "The index has no health analysis yet.",
    "policy_invalid": "The check policy file does not parse.",
    "change_unreadable": "The change named could not be read from git.",
    "no_baseline": "There is no baseline to compare against.",
    "base_not_found": "The base revision does not exist.",
    "baseline_unreadable": "The stored baseline could not be read.",
    "baseline_unwritable": "The baseline could not be written.",
    "dismissals_invalid": "security-dismissals.yaml does not parse or holds an invalid entry.",
    "dismissal_refused": "The dismissal breaks a rule: its reason, note or expiry.",
    "agent_cannot_confirm": "Confirming a dismissal is a person's call, so an agent cannot do it.",
    "diff_failed": "git could not produce the diff.",
    "git_failed": "A git command failed.",
    "internal_error": "The evaluation failed unexpectedly.",
    "index_predates_doc_drift": "The index was written before drift findings were stored.",
    "no_report": "No coverage report was found or named.",
    "report_misaligned": "Every mapped coverage file was dropped as not matching the code.",
    "strict_unmapped": "--strict: some report files did not map to the repo tree.",
    "no_per_test_map": "There is no per-test coverage map to export.",
    # Plugins and sources.
    "unknown_seam": "No plugin seam has the name given.",
    "bad_name": "The plugin name is not a valid package name.",
    "dir_not_empty": "The target folder is not empty.",
    "write_failed": "Files could not be written.",
    "unknown_source": "No issue source has the name given.",
    "unknown_plugin": "No catalog plugin has the id given.",
    "install_failed": "The plugin install command failed, or the plugin was not found after it.",
    # Evidence and perf.
    "ci_file_exists": "The CI file to write already exists.",
    "ci_needs_write": "--ci names a file that only --write writes.",
    "no_ci_command": "No CI command to write for this repo.",
    "invalid_checkout_root": "--checkout-root is not a folder.",
    "missing_workload": "The evidence names no workload and --workload was not given.",
    "unreadable_file": "An evidence file could not be read.",
    "missing_class": "--class was not given and the file does not imply one.",
    "invalid_class": "--class names a class the file cannot be.",
    "invalid_evidence": "The evidence file does not parse as its format.",
    "not_stored": "The evidence run stored nothing.",
    "nothing_matched": "No row in the evidence matched an indexed file.",
    "mostly_unmapped": "Most of the evidence names files the index does not have.",
    "max_workloads": "The repo already holds the most workloads it keeps.",
    "profiler_missing": "The profiler the command needs is not installed.",
    "unsupported": "The command cannot be profiled here.",
    "not_a_checkout": "The folder is not a checkout to profile in.",
    "timed_out": "The profiled command ran past its time limit.",
    "duration_refused": "The profile duration given is out of range.",
    "slower": "perf measure found the change slower (a verdict, check_failed).",
    "behaviour_changed": "The check fails on head, so there is no speed verdict.",
    "regressed": "perf check found a regression (a verdict, check_failed).",
    "baseline_failed": "The baseline run failed, so there is nothing to compare.",
    "usage": "The perf options given cannot be used together.",
    "unrenderable_command": "The command to time cannot be written out to run again.",
    "command_failed": "The timed command failed.",
    "command_mismatch": "The baseline timed a different command.",
    "check_failed": "The check command fails on the base, so nothing was timed.",
    "check_flaky": "The check command failed, then passed on a second run.",
    "check_mismatch": "The baseline was saved with a different check command.",
    "check_timed_out": "The check command timed out.",
    "machine_mismatch": "The baseline was measured on other hardware.",
    "baseline": "The baseline could not be found or prepared.",
    "io_error": "A file the run needs could not be read or written.",
    "interrupted": "Interrupted before anything was measured or saved.",
    "unmeasurable": "The run times cannot be compared (a run timed at zero).",
    "cannot_judge": "Nothing stored to judge the run against.",
    "no_exact_evidence": "No measured evidence to save as a baseline.",
    "store_error": "The evidence store could not be read.",
}


def reasoned_error(
    message: str, *, reason: str, next_step: str | None = None
) -> click.ClickException:
    """A ``ClickException`` that also names a coarse, non-identifying reason.

    ``reason`` is a stable snake_case slug from :data:`FAILURE_REASONS`, never a
    message and never anything derived from user input: it lands in anonymous
    telemetry under the same privacy contract as every other outcome field.
    ``next_step`` is the one thing to do next, usually a command to paste; it is
    printed on its own line as ``Next: <step>``.
    """
    if next_step:
        message = f"{message}\nNext: {next_step}"
    exc = click.ClickException(message)
    exc.reason = reason  # type: ignore[attr-defined]  # read by the root group's telemetry
    return exc


def no_index_error(repo_path: object, *, otherwise: str = "") -> click.ClickException:
    """What a command that reads the index says where there is none.

    ``otherwise`` is the command's other way out, as ``pass --x to do y``.
    """
    return reasoned_error(
        f"{repo_path} has no repowise index, here or in a folder above it. Run "
        f"`repowise init` at the repository root{f', or {otherwise}' if otherwise else ''}.",
        reason="no_index",
    )


def with_reason(exc: _E, reason: str) -> _E:
    """*exc* with the same coarse ``reason`` slug as :func:`reasoned_error`.

    For the exceptions a command ends on that are not a ``ClickException``: a
    ``BadParameter`` for a refused option, or the ``click.exceptions.Exit`` a
    refusal or a "nothing was stored" outcome raises after printing its message.
    The root group records it only when *exc* ends the command.
    """
    exc.reason = reason  # type: ignore[attr-defined]  # read by the root group's telemetry
    return exc


def failed_exit(reason: str, code: int = 1) -> click.exceptions.Exit:
    """The non-zero exit for a command that has already said why it stopped.

    For a site that printed its message, or emitted a JSON document, and then
    ends the run: ``with_reason(click.exceptions.Exit(code), reason)``.
    """
    return with_reason(click.exceptions.Exit(code), reason)
