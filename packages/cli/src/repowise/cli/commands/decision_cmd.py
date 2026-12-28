"""``repowise decision`` — manage decision records."""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass, replace
from pathlib import Path
from typing import NamedTuple

import click
import structlog
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table

from repowise.cli.commands import _tool_adapters as _ta
from repowise.cli.commands.decision_batch import (
    ID_REMEDY,
    _decision_stores,
    _emit_batch,
    _emit_single,
    _expand_ref,
    _open_store,
    _print_note,
    _require_ids,
    _resolve_decision_id,
    _review_batch,
    _Signer,
    _signer,
    _signing_options,
    _split_ids_and_path,
)
from repowise.cli.errors import reasoned_error
from repowise.cli.exit_codes import EXIT_NEEDS_HUMAN
from repowise.cli.helpers import (
    console,
    ensure_repowise_dir,
    resolve_command_target,
    run_async,
)
from repowise.cli.output import emit_json, emit_refusal, format_option, notice_console
from repowise.cli.worktree import detect_worktree_base
from repowise.core.analysis.decisions.lifecycle import (
    AGENT_ACCEPTANCE_DISABLED_BLOCKER,
    AGENT_ACCEPTANCE_REMEDY,
    AGREEMENT_KIND,
    ARCHITECTURAL_KIND,
    DECISION_KINDS,
    NO_ACCEPTANCE_IDENTITY_BLOCKER,
    NO_DECISION_BLOCKER,
    NO_EVIDENCE_BLOCKER,
    NO_RATIONALE_BLOCKER,
    NO_SCOPE_BLOCKER,
    RULE_DRIFTED,
    rule_drift_reason,
)
from repowise.core.analysis.decisions.provenance import LISTABLE_SOURCES
from repowise.core.precedent.currency import describe_decision_currency
from repowise.core.redaction import redact_secrets

#: Every source a stored record can carry, plus the no-filter sentinel.
_SOURCE_CHOICES: tuple[str, ...] = (*LISTABLE_SOURCES, "all")


def _resolve_decision_repo(path: str | None, fmt: str = "table", *, needs_store: bool = True):
    """Resolve the repo path for decision subcommands.

    Honors workspace auto-detection: in workspace mode without an explicit
    path, targets the primary repo and, in human output, prints a one-line
    notice saying so. JSON callers get none: they are agents calling run
    after run, for whom a repeated stderr line is only noise.

    With ``needs_store`` (the default) the returned path is the checkout whose
    index the command should read and write; see :func:`_checkout_with_index`.
    Commands that only touch config files pass ``needs_store=False``.
    """

    target = resolve_command_target(path=path)
    if fmt == "json":
        repo_path = target.single_repo_path()
    else:
        repo_path = target.narrow(notice_console(fmt), command="decision", repo_option=False)
    return _checkout_with_index(repo_path, fmt) if needs_store else repo_path


def _checkout_with_index(repo_path: Path, fmt: str) -> Path:
    """The checkout whose index a decision command should use.

    A linked worktree that was never indexed answers to its base checkout,
    the way ``init`` and ``update`` already treat it; otherwise the record
    lands in a fresh store nothing else reads and is lost with the worktree.
    With no index anywhere the command refuses instead of creating one.
    """
    from repowise.core.persistence.database import has_db_store

    if has_db_store(repo_path):
        return repo_path
    base = detect_worktree_base(repo_path)
    if base is not None and has_db_store(base):
        notice_console(fmt).print(
            f"[dim]No index in this worktree; using the base checkout's at {base}.[/dim]"
        )
        return base
    emit_refusal(
        "no_index",
        f"No index found at {repo_path}.",
        fmt,
        remedy="Run `repowise init` first.",
    )
    raise AssertionError("unreachable")  # emit_refusal exits; keeps the return type honest


def _describe_signature(acceptance) -> dict | None:
    """Who signed *acceptance*, as a label and its parts. ``None`` for a candidate.

    No stored kind reads as ``unrecorded``, never as a person's. The verb
    comes from the action: the same log records withdrawals.
    """
    if acceptance is None:
        return None
    who = acceptance.accepter or acceptance.artifact
    kind = acceptance.accepter_kind or "unrecorded"
    label = f"{who} ({kind})"
    if acceptance.accepter_session:
        label += f", session {acceptance.accepter_session}"
    return {
        "label": label,
        "verb": acceptance.action.replace("_", " ").capitalize(),
        "accepter": who,
        "kind": kind,
        "session": acceptance.accepter_session,
        "action": acceptance.action,
        # What the signer went on; `confirm --evidence` is stored only here.
        "evidence": json.loads(acceptance.evidence_json or "[]"),
    }


def _load_policies(repo_path: Path) -> list:
    """The resolved policy of every checkout a decision write goes to.

    A worktree's copy of the settings must not let an agent do what the base
    checkout's forbid.
    """
    from repowise.cli.commands.decision_config_cmd import _load

    return [_load(store).policy for store in _decision_stores(repo_path)]


@click.group("decision")
def decision_group() -> None:
    """Manage architectural decision records."""
    # Unconfigured, structlog prints every level to stdout, so a routine core
    # debug line (a git timeout while dating a record) landed in `decision show`.
    # Scoped to this group: doing it at the CLI root would make light commands
    # like `expand` import structlog. Warnings still print; --format json
    # silences further through format_option.
    import logging

    structlog.configure(
        wrapper_class=structlog.make_filtering_bound_logger(logging.WARNING),
        cache_logger_on_first_use=False,
    )


def _register_config_commands() -> None:
    """Attach the capture-control commands.

    They live in their own module (policy resolution, presets, per-source
    switches) and are attached here so ``decision`` stays one group.
    """
    from repowise.cli.commands.decision_config_cmd import (
        config_group,
        llm_command,
        source_group,
    )

    decision_group.add_command(config_group)
    decision_group.add_command(source_group)
    decision_group.add_command(llm_command)

    from repowise.cli.commands.decision_review_cmd import (
        candidates_command,
        dedupe_command,
        discover_command,
        export_command,
        import_command,
        merge_command,
        migrate_command,
        pin_command,
        reaffirm_command,
        split_command,
        status_command,
        unpin_command,
    )
    from repowise.cli.commands.decision_sync_cmd import pull_command, push_command

    for command in (
        migrate_command,
        candidates_command,
        discover_command,
        reaffirm_command,
        pin_command,
        unpin_command,
        merge_command,
        dedupe_command,
        split_command,
        export_command,
        import_command,
        push_command,
        pull_command,
        status_command,
    ):
        decision_group.add_command(command)


_register_config_commands()


# ---------------------------------------------------------------------------
# decision add
# ---------------------------------------------------------------------------


@dataclass
class _DecisionFields:
    """The answers ``add`` records, whether they came from flags or prompts."""

    #: ``None`` when no flag named it: a re-add then keeps the stored kind.
    kind: str | None
    title: str | None
    context: str | None
    decision: str | None
    rationale: str | None
    alternatives: list[str]
    consequences: list[str]
    affected_files: list[str]
    tags: list[str]


@decision_group.command("add")
@click.argument("path", required=False, default=None)
@click.option(
    "--title",
    default=None,
    help="Decision title (short). With --agent, defaults to the decision's first words.",
)
@click.option("--context", default=None, help="What forced this decision?")
@click.option("--decision", "decision_text", default=None, help="What was chosen?")
@click.option("--rationale", default=None, help="Why it was chosen.")
@click.option(
    "--alternative", "alternatives", multiple=True, help="A rejected alternative. Repeatable."
)
@click.option(
    "--consequence", "consequences", multiple=True, help="A tradeoff accepted. Repeatable."
)
@click.option(
    "--affects", "affected", multiple=True, help="A file or module this governs. Repeatable."
)
@click.option("--tag", "tags", multiple=True, help="A tag. Repeatable.")
@click.option(
    "--evidence-commit",
    "evidence_commits",
    multiple=True,
    help="A commit this decision was made in. Repeatable.",
)
@click.option(
    "--kind",
    type=click.Choice(DECISION_KINDS),
    default=None,
    help="'architectural' (default) governs the code; 'agreement' governs how the work "
    "is done.",
)
@_signing_options
@format_option()
def decision_add(
    path: str | None,
    title: str | None,
    context: str | None,
    decision_text: str | None,
    rationale: str | None,
    alternatives: tuple[str, ...],
    consequences: tuple[str, ...],
    affected: tuple[str, ...],
    tags: tuple[str, ...],
    evidence_commits: tuple[str, ...],
    kind: str | None,
    agent: str,
    agent_session: str,
    fmt: str,
) -> None:
    """Add a decision, interactively or from flags.

    With --title and --decision, records without prompting and prints the new
    id, so a script or an agent can call it. Everything else is optional. An
    agent may leave out --title: it defaults to the decision's opening words.

    `--kind agreement` records a working agreement: a rule about how the work
    is conducted, which names no file and is not checked against the code.

    A flag-driven record lands as `proposed`, where the prompts record `active`.
    A person answering eight questions has reviewed the decision; a caller
    inferring one from a diff has not, and the store should be able to tell
    them apart. An agent's record that cites its commit comes into force when
    that commit lands on the default branch; `repowise decision confirm <id>`
    puts any other one in force.

    Adding a title that already exists updates that record: a field left out
    keeps its stored value, and the output says which fields were kept.

    `--agent <slug>` records the decision as that agent's (source `agent`),
    so review can tell it from one a person typed. It needs the flags.
    """
    signer = _signer(agent, agent_session)
    # A person running the command with a decision and no title is asked for
    # the rest; an agent recording what it just did is not asked anything.
    title = title or (_title_from(decision_text) if agent else None)
    non_interactive = bool(title and decision_text)
    if not non_interactive:
        _refuse_partial_flags(
            fmt,
            title, context, decision_text, rationale,
            alternatives, consequences, affected, tags, evidence_commits,
            agent, agent_session,
        )

    checkout = _resolve_decision_repo(path, fmt, needs_store=False)
    repo_path = _checkout_with_index(checkout, fmt)
    ensure_repowise_dir(repo_path)

    status = "proposed" if non_interactive else "active"
    if non_interactive:
        fields = _DecisionFields(
            kind=kind,
            title=title,
            context=context,
            decision=decision_text,
            rationale=rationale,
            alternatives=list(alternatives),
            consequences=list(consequences),
            affected_files=list(affected),
            tags=list(tags),
        )
    else:
        fields = _prompt_decision_fields(kind or ARCHITECTURAL_KIND)

    stored = run_async(
        _persist_decision(repo_path, fields, status, list(evidence_commits), signer)
    )
    if stored.status == "proposed" and not non_interactive:
        console.print(
            "[yellow]Stored as a candidate: it names no files, so it cannot be "
            "checked against the code.[/yellow]\n"
            f"[dim]repowise decision confirm {stored.id[:8]} --scope <path>[/dim]"
        )

    # The files of the checkout it was run in: the base may not have them yet.
    warnings = [*stored.missed, *_collect_add_warnings(checkout, stored.fields, stored.kind)]
    if stored.vector_write_deferred:
        warnings.append(
            "Search indexing was deferred by a running update. "
            "Repeat this decision add command when the update finishes."
        )
    _report_added(repo_path, stored, fmt, warnings=warnings, commits=evidence_commits)


#: Longest derived title, in characters.
_DERIVED_TITLE_CAP = 80


def _title_from(decision_text: str | None) -> str | None:
    """A short title from the decision itself: its opening words, cut at a word.

    A title is how a decision is listed and how a re-add finds the record it
    updates; it is not part of what puts a decision in force, so deriving it
    costs the contract nothing and saves the agent a flag. The whole text, not
    its first sentence, so two decisions share a derived title only when their
    first :data:`_DERIVED_TITLE_CAP` characters do. Ceiling: two that do fold
    into one record, as two equal hand-written titles always have.
    """
    text = " ".join((decision_text or "").split()).rstrip(".")
    if not text.strip(".!?;:, "):
        return None
    if len(text) <= _DERIVED_TITLE_CAP:
        return text
    return text[:_DERIVED_TITLE_CAP].rsplit(" ", 1)[0].rstrip(",;:") + "…"


def _is_path_under_repo(repo_root: Path, raw_path: str) -> bool:
    """Return True if raw_path resolves to an existing file or directory under repo_root."""
    clean = raw_path.strip()
    if not clean:
        return True
    try:
        target = (repo_root / clean).resolve()
        return target.is_relative_to(repo_root) and target.exists()
    except (OSError, RuntimeError, ValueError):
        return False


def _collect_path_warnings(repo_path: Path, paths: list[str]) -> list[str]:
    """Return advisory warnings for any affected paths not found under repo_path."""
    resolved_root = repo_path.resolve()
    seen: set[str] = set()
    warnings: list[str] = []
    for p in paths:
        if not p.strip() or _is_path_under_repo(resolved_root, p) or p in seen:
            continue
        seen.add(p)
        warnings.append(f"affects path not found: {p}")
    return warnings


def _collect_add_warnings(
    repo_path: Path, fields: _DecisionFields, kind: str
) -> list[str]:
    """Collect non-blocking advisory warnings for missing rationale or affects paths.

    An unresolvable ``--affects`` path still persists because the file may be
    created later in the branch, but surfaces a warning so the author knows the
    record currently governs nothing. Agreements govern conduct rather than files
    and are exempt from path checks.
    """
    warnings: list[str] = []
    if kind != AGREEMENT_KIND:
        warnings.extend(_collect_path_warnings(repo_path, fields.affected_files))
    if not (fields.rationale and fields.rationale.strip()):
        warnings.append("no rationale given")
    return warnings


def _build_decision_next_command(stored: _Persisted) -> str:
    agent_flag = f" --agent {stored.agent}" if stored.agent else ""
    blockers = set(stored.blockers)
    needed: list[str] = []
    if NO_DECISION_BLOCKER in blockers:
        needed.append("--decision <text>")
    if NO_RATIONALE_BLOCKER in blockers:
        needed.append("--reason <rationale>")
    if NO_SCOPE_BLOCKER in blockers:
        needed.append("--scope <path>")
    if NO_EVIDENCE_BLOCKER in blockers or not needed:
        needed.append("--evidence <commit|file>")
    return f"confirm {stored.id}{agent_flag} {' '.join(needed)}"


def _build_decision_added_payload(
    stored: _Persisted, warnings: list[str] | None = None
) -> dict[str, object]:
    # The full id: a caller passes it back to `confirm` or `show`.
    payload: dict[str, object] = {
        "id": stored.id,
        "title": stored.title,
        "status": stored.status,
        "kind": stored.kind,
        "existed": stored.existed,
    }
    if stored.existed:
        payload["kept"] = stored.kept
    if warnings:
        payload["warnings"] = list(warnings)
    if stored.blockers:
        payload["blockers"] = stored.blockers
        payload["next"] = _build_decision_next_command(stored)
    return payload


def _report_added(
    repo_path: Path,
    stored: _Persisted,
    fmt: str,
    warnings: list[str] | None = None,
    commits: tuple[str, ...] = (),
) -> None:
    """Print what ``add`` stored, naming the fields a re-add kept, and when it governs."""
    if fmt == "json":
        emit_json(
            {"repo": str(repo_path), "decision": _build_decision_added_payload(stored, warnings)}
        )
        return
    verb = "Updated existing decision" if stored.existed else "Decision recorded"
    kept = f"; kept stored {', '.join(stored.kept)}" if stored.kept else ""
    console.print(
        f"\n[green]{verb}[/green] [dim]({stored.status}{kept})[/dim] — "
        f"ID: [bold]{stored.id[:8]}[/bold]"
    )
    for warning in warnings or []:
        console.print(f"[yellow]{escape(warning)}[/yellow]")
    if stored.status == "proposed" and not stored.blockers:
        if stored.agent and commits:
            console.print(
                "[dim]It comes into force when its commit lands on the default branch.[/dim]"
            )
        elif not stored.agent:
            console.print(
                f"[dim]Not in force yet: repowise decision confirm {stored.id[:8]} "
                "puts it in force.[/dim]"
            )


def _refuse_partial_flags(fmt: str, *given) -> None:
    """Stop a half-filled command line before it reaches the prompts.

    Falling through to the prompts would hang a caller that has no stdin.
    """
    if any(given) or fmt == "json":
        is_non_interactive = fmt == "json" or not sys.stdin.isatty()

        if is_non_interactive:
            # given[0] corresponds to title, given[2] corresponds to decision_text
            title = given[0] if len(given) > 0 else None
            decision_text = given[2] if len(given) > 2 else None

            missing = []
            if not title:
                missing.append("--title")
            if not decision_text:
                missing.append("--decision")

            missing_str = " and ".join(missing) if missing else "required flags"
            guidance = (
                f"Pass {missing_str}, e.g. "
                '`repowise decision add --title "<what>" --decision "<chosen>" '
                "[--rationale ...] [--affects <path>]`; with --agent, --title may be left out."
            )
        else:
            guidance = (
                "Run `repowise decision add` with no flags to be "
                "prompted for each field instead."
            )

        _ta.emit_error(
            {
                "error": "--title and --decision are both required to add a "
                "decision without prompting (--decision alone with --agent).",
                "guidance": guidance,
            },
            fmt,
            reason="invalid_args",
        )


def _split_csv(raw: str) -> list[str]:
    return [part.strip() for part in raw.split(",") if part.strip()]


def _non_blank(value: str) -> str:
    if not value.strip():
        raise click.BadParameter("state what was chosen")
    return value


def _prompt_decision_fields(kind: str) -> _DecisionFields:
    """Ask for each field in turn; *kind* is the flag's value, offered as default."""
    console.print("[bold]Add Decision[/bold]\n")

    kind = click.prompt(
        "Kind (architectural = about the code, agreement = about how we work)",
        type=click.Choice(DECISION_KINDS),
        # The flag, so `--kind agreement` alone is not silently discarded
        # by falling through to the prompts.
        default=kind,
    )
    title = click.prompt("Decision title (short)")
    context = click.prompt("Context (what forced this decision?)", default="")
    # Asked again on a blank answer: acceptance refuses a record with no
    # decision text, and that refusal would discard every answer given here.
    decision_text = click.prompt("Decision (what was chosen?)", value_proc=_non_blank)
    rationale = click.prompt("Rationale (why?)", default="")
    alternatives = _split_csv(
        click.prompt("Rejected alternatives (comma-separated, optional)", default="")
    )
    consequences = _split_csv(
        click.prompt("Tradeoffs/consequences (comma-separated, optional)", default="")
    )
    affected_files: list[str] = []
    if kind == ARCHITECTURAL_KIND:
        # An agreement names no file by definition, so asking is asking a
        # question whose only right answer is blank.
        affected_files = _split_csv(
            click.prompt(
                "Affected files/modules (comma-separated; required to make it govern)",
                default="",
            )
        )
    tags = _split_csv(
        click.prompt(
            "Tags (comma-separated: auth, database, api, performance, security, infra, testing)",
            default="",
        )
    )
    return _DecisionFields(
        kind=kind,
        title=title,
        context=context,
        decision=decision_text,
        rationale=rationale,
        alternatives=alternatives,
        consequences=consequences,
        affected_files=affected_files,
        tags=tags,
    )


class _Persisted(NamedTuple):
    """What ``add`` stored, and whether it restated an existing record."""

    id: str
    title: str
    status: str
    kind: str
    existed: bool
    kept: list[str]
    blockers: tuple[str, ...] = ()
    agent: str = ""
    vector_write_deferred: bool = False
    #: The answers with the kept stored ones filled in.
    fields: _DecisionFields | None = None
    #: One line per index that did not take the record.
    missed: tuple[str, ...] = ()


#: Restatable fields, and the column each list field is stored in.
_RESTATED_TEXT = ("context", "rationale")
_RESTATED_LISTS = (
    ("alternatives", "alternatives_json"),
    ("consequences", "consequences_json"),
    ("affected_files", "affected_files_json"),
    ("tags", "tags_json"),
)


def _keep_stored_fields(fields: _DecisionFields, rec) -> list[str]:
    """Fill the fields this re-add left empty from *rec*; return their names.

    A retried add often repeats only some flags, and writing blanks over the
    stored scope or rationale would drop them without a word.
    """
    kept: list[str] = []
    for name in _RESTATED_TEXT:
        if not getattr(fields, name) and getattr(rec, name):
            setattr(fields, name, getattr(rec, name))
            kept.append(name)
    for name, column in _RESTATED_LISTS:
        stored = json.loads(getattr(rec, column) or "[]")
        if not getattr(fields, name) and stored:
            setattr(fields, name, stored)
            kept.append(name)
    if fields.kind is None:
        fields.kind = rec.kind
    return kept


def _merged_commits(rec, given: list[str]) -> list[str] | None:
    """The stored commits plus *given*; ``None`` leaves the stored column alone."""
    if not given:
        return None
    stored = json.loads(rec.evidence_commits_json or "[]") if rec is not None else []
    return list(dict.fromkeys([*stored, *given]))


async def _persist_decision(
    repo_path: Path,
    fields: _DecisionFields,
    status: str,
    evidence_commits: list[str],
    signer: _Signer,
) -> _Persisted:
    """Write the record to each index it belongs in; one that fails is only reported."""
    done: list[tuple[Path, _Persisted]] = []
    failed: list[click.ClickException] = []
    for store in _decision_stores(repo_path):
        try:
            # A copy: what one index already stores must not fill in the other's.
            stored = await _persist_in_store(
                store, replace(fields), status, evidence_commits, signer
            )
            done.append((store, stored))
        except click.ClickException as exc:
            failed.append(exc)
    if not done:
        raise failed[-1]
    where, stored = done[-1]
    return stored._replace(
        vector_write_deferred=any(row.vector_write_deferred for _, row in done),
        missed=tuple(
            f"Recorded only in the index at {where}. {exc.format_message()}" for exc in failed
        ),
    )


async def _persist_in_store(
    repo_path: Path,
    fields: _DecisionFields,
    status: str,
    evidence_commits: list[str],
    signer: _Signer,
) -> _Persisted:
    """Write the record, accept it when the prompts earned that."""
    from repowise.core.persistence import get_session, upsert_decision, upsert_repository
    from repowise.core.persistence.crud.decisions import find_decision_by_title

    # Not ``cli``: an agent's record gets no self-authored evidence exemption
    # at acceptance.
    source = "agent" if signer.agent else "cli"
    async with _open_store(repo_path) as sf:
        async with get_session(sf) as session:
            repo = await upsert_repository(session, name=repo_path.name, local_path=str(repo_path))
            existing = await find_decision_by_title(
                session, repo.id, fields.title, source=source
            )
            kept = _keep_stored_fields(fields, existing) if existing is not None else []
            rec = await upsert_decision(
                session,
                repository_id=repo.id,
                title=fields.title,
                status=status,
                context=fields.context or "",
                decision=fields.decision,
                rationale=fields.rationale or "",
                alternatives=fields.alternatives,
                consequences=fields.consequences,
                affected_files=fields.affected_files,
                # None derives them from the files; [] would clear them.
                affected_modules=None,
                tags=fields.tags,
                # What the capture hook suppresses on: without it, the hook
                # asks again next session for a commit already recorded.
                evidence_commits=_merged_commits(existing, evidence_commits),
                kind=fields.kind,
                source=source,
                # No confidence: upsert_decision scores a manual entry.
            )
            await _note_agent_signer(session, rec, signer)
            # An architectural decision needs files to govern, so without them
            # it stays a candidate for ``confirm --scope``. An agreement names no
            # file by definition; its scope is the repository.
            if status == "active" and (fields.affected_files or fields.kind == AGREEMENT_KIND):
                await _accept_answered_prompts(session, rec, repo_path)

            embed = (rec.id, rec.title, rec.decision or "", rec.evidence_file)
            repository_id = repo.id
            # A different title means the derived id folded this onto a record
            # stating the same decision, which is an update too.
            from repowise.core.persistence.crud.authority import record_blockers

            existed = existing is not None or rec.title != fields.title
            blockers = tuple(record_blockers(rec))
            stored = _Persisted(
                rec.id, rec.title, rec.status, rec.kind, existed, kept, blockers, signer.agent,
                fields=fields,
            )

        # After the session commits, so a network embed never holds the write
        # transaction or vectors an uncommitted record.
        deferred = await _embed_decision(repo_path, *embed, repository_id=repository_id)
    return stored._replace(vector_write_deferred=deferred)


async def _note_agent_signer(session, rec, signer: _Signer) -> None:
    """Keep who proposed an agent's record in its review row; the record has no column for it.

    A restated record keeps its first source, so only an agent's own is noted.
    """
    from repowise.core.persistence.crud.authority import upsert_candidate_meta

    if signer.agent and rec.source == "agent":
        await upsert_candidate_meta(
            session, rec, grounding={"agent": signer.agent, "session": signer.session}
        )


async def _accept_answered_prompts(session, rec, repo_path: Path) -> None:
    """Record the answered prompts as an acceptance, like any other."""
    from repowise.core.analysis.decisions.accepter import resolve_accepter
    from repowise.core.persistence.crud.authority import (
        AcceptanceRefusedError,
        accept_decision,
    )

    try:
        await accept_decision(session, rec, accepter=resolve_accepter(repo_path))
    except AcceptanceRefusedError as exc:
        raise reasoned_error(
            f"Cannot accept this decision: {exc}.", reason="acceptance_refused"
        ) from exc


async def _embed_decision(
    repo_path: Path,
    decision_id: str,
    title: str,
    decision: str,
    evidence_file: str | None,
    *,
    repository_id: str | None = None,
) -> bool:
    """Write the record's vector and report whether an active writer deferred it.

    Without it a manual entry is invisible to semantic dedup in both
    directions until the next reindex: it can neither find a duplicate nor be
    found as one. Best-effort, like the mined write path, and a no-op when the
    repo has no real embedder, because a keyless user must still be able to
    record a decision.
    """
    from repowise.cli.providers.embedders import build_embedder, resolve_embedder_for_repo
    from repowise.cli.providers.vector_store import (
        build_vector_store,
        recover_pending_decision_vectors,
    )
    from repowise.core.analysis.decisions.semantic_match import upsert_decision_vector
    from repowise.core.providers.embedding import is_semantic_embedder
    from repowise.core.update_lock import holding_update_lock

    try:
        # Before building the store, which would create its directory for a
        # repo whose embedder cannot fill it.
        embedder = build_embedder(resolve_embedder_for_repo(repo_path), repo_path)
        if not is_semantic_embedder(embedder):
            return False
        with holding_update_lock(repo_path) as locked:
            if not locked:
                return True
            store = build_vector_store(repo_path, embedder)
            if store is None:
                return False
            try:
                await recover_pending_decision_vectors(repo_path, store)
                if repository_id is not None:
                    from repowise.cli.helpers import repo_index_session
                    from repowise.core.persistence.models import DecisionRecord

                    async with repo_index_session(repo_path) as opened:
                        if opened is None or opened[1] != repository_id:
                            return False
                        record = await opened[0].get(DecisionRecord, decision_id)
                        if record is None or (
                            record.title, record.decision or "", record.evidence_file
                        ) != (title, decision, evidence_file):
                            return False
                await upsert_decision_vector(
                    store,
                    decision_id,
                    title=title,
                    decision=decision,
                    evidence_file=evidence_file,
                )
            finally:
                await store.close()
    except Exception as err:
        # Covers resolving and building the store. The embed call itself
        # swallows its own failures, so this does not see those.
        structlog.get_logger(__name__).debug(
            "decision.embed_skipped", decision_id=decision_id, error=redact_secrets(str(err))
        )
    return False


# ---------------------------------------------------------------------------
# decision list
# ---------------------------------------------------------------------------


@decision_group.command("list")
@click.argument("path", required=False, default=None)
@click.option(
    "--status",
    type=click.Choice(["proposed", "active", "deprecated", "superseded", "dismissed", "all"]),
    default="all",
)
@click.option(
    "--source",
    type=click.Choice(_SOURCE_CHOICES),
    default="all",
)
@click.option("--proposed", is_flag=True, default=False, help="Show only proposed decisions.")
@click.option(
    "--stale-only",
    is_flag=True,
    default=False,
    help="Show only accepted decisions whose code has moved enough to need review.",
)
@click.option(
    "--limit",
    type=click.IntRange(min=1),
    default=100,
    show_default=True,
    help="Max rows listed.",
)
@click.option("--all", "show_all", is_flag=True, default=False, help="List every matching row.")
@format_option()
def decision_list(
    path: str | None,
    status: str,
    source: str,
    proposed: bool,
    stale_only: bool,
    limit: int,
    show_all: bool,
    fmt: str,
) -> None:
    """List architectural decision records."""
    repo_path = _resolve_decision_repo(path, fmt)
    decisions = run_async(
        _query_decisions(
            repo_path,
            status=status if status != "all" else ("proposed" if proposed else None),
            source=source if source != "all" else None,
            stale_only=stale_only,
        )
    )

    # Narrowed before the cut so --stale-only and the total cover every row,
    # not just the first page.
    decisions = _narrow(decisions, proposed=proposed)
    total = len(decisions)
    shown = decisions if show_all else decisions[:limit]
    delivered = run_async(_deliveries(repo_path, [d.id for d in shown])) if shown else None

    if fmt == "json":
        emit_json(
            {
                "repo": str(repo_path),
                "total": total,
                "truncated": len(shown) < total,
                "decisions": [_listed_json(d, delivered) for d in shown],
            }
        )
        return

    if not shown:
        console.print("[dim]No decisions found.[/dim]")
        return
    _print_decision_table(shown, delivered)
    if len(shown) < total:
        console.print(
            f"[dim]Showing {len(shown)} of {total} decisions; "
            "--limit N or --all lists more.[/dim]"
        )
    else:
        console.print(f"[dim]{total} decisions.[/dim]")


def _narrow(decisions: list, *, proposed: bool) -> list:
    """Apply ``--proposed`` to what the query returned."""
    if proposed:
        decisions = [d for d in decisions if d.status == "proposed"]
    return decisions


def _listed_json(d, delivered=None) -> dict:
    return {
        # Full id, not the table's 8-char prefix: the prefix exists to fit a
        # column, and every id-taking subcommand accepts either.
        "id": d.id,
        "title": d.title,
        "status": d.status,
        "source": d.source,
        "confidence": d.confidence,
        "staleness_score": d.staleness_score,
        "created_at": d.created_at.isoformat() if d.created_at else None,
        **_delivery_json(delivered, d.id),
    }


def _delivery_json(delivered, decision_id: str) -> dict:
    """How often agents were shown the record and when last; null when not recorded."""
    seen = (delivered or {}).get(decision_id)
    return {
        "delivered_count": seen.count if seen else None,
        "last_delivered_at": seen.last_at.isoformat() if seen and seen.last_at else None,
    }


async def _deliveries(repo_path: Path, decision_ids: list[str]):
    """Per-record delivery counts from the hook ledger, or None when it cannot be read.

    A display extra: a failure here reads as "not recorded", never as a failed command.
    """
    from repowise.core.persistence import get_session
    from repowise.core.sessions.deliveries import decision_deliveries

    try:
        async with _open_store(repo_path) as sf, get_session(sf) as session:
            return await decision_deliveries(session, repo_path, decision_ids)
    except Exception:
        return None


async def _query_decisions(
    repo_path: Path, *, status: str | None, source: str | None, stale_only: bool = False
) -> list:
    from repowise.core.persistence import (
        get_session,
        get_stale_decisions,
        list_decisions,
        upsert_repository,
    )

    async with _open_store(repo_path) as sf, get_session(sf) as session:
        repo = await upsert_repository(session, name=repo_path.name, local_path=str(repo_path))
        rows = await list_decisions(
            session,
            repo.id,
            status=status,
            source=source,
            include_proposed=True,
            # Every row: the command counts and narrows them before cutting a
            # page. Fine at a few thousand records; a COUNT query is the upgrade.
            limit=None,
        )
        # Stale means what `decision health` counts, so the two agree.
        return await get_stale_decisions(session, repo.id, rows) if stale_only else rows


_STATUS_COLORS = {
    "active": "green",
    "proposed": "yellow",
    "deprecated": "red",
    "superseded": "dim",
    "dismissed": "dim",
}


def _print_decision_table(decisions: list, delivered=None) -> None:
    table = Table(title="Architectural Decisions")
    table.add_column("ID", style="dim", width=8)
    # Wraps rather than cuts: the title is the record's name.
    table.add_column("Title", max_width=40)
    table.add_column("Status")
    table.add_column("Source", style="dim")
    table.add_column("Conf.", justify="right")
    table.add_column("Stale", justify="right")
    # Times agents were shown it; blank when no hook ledger was readable.
    table.add_column("Shown", justify="right")
    table.add_column("Created", style="dim")

    for d in decisions:
        color = _STATUS_COLORS.get(d.status, "white")
        stale_str = f"{d.staleness_score:.1f}" if d.staleness_score > 0 else "-"
        created = d.created_at.strftime("%Y-%m-%d") if d.created_at else ""
        table.add_row(
            d.id[:8],
            d.title,
            f"[{color}]{d.status}[/{color}]",
            d.source,
            f"{d.confidence:.0%}",
            stale_str,
            str(delivered[d.id].count) if delivered and d.id in delivered else "",
            created,
        )

    console.print(table)


# ---------------------------------------------------------------------------
# decision show
# ---------------------------------------------------------------------------


@decision_group.command("show")
@click.argument("decision_id")
@click.argument("path", required=False, default=None)
@format_option()
def decision_show(decision_id: str, path: str | None, fmt: str) -> None:
    """Show full details of a decision record."""
    repo_path = _resolve_decision_repo(path, fmt)
    rec, signed, accepted_at, issues = run_async(_load_decision(repo_path, decision_id))
    if rec is None:
        emit_refusal(
            "decision_not_found",
            f"Decision not found: {decision_id}",
            fmt,
            query=decision_id,
            remedy=ID_REMEDY,
        )

    # Asked of git at read time: affordable for one record on demand, never on
    # the hook or update path. None means git could not decide.
    currency = describe_decision_currency(
        repo_path,
        created_at=rec.created_at,
        nodes=json.loads(rec.affected_files_json or "[]"),
        evidence_commits=json.loads(rec.evidence_commits_json or "[]"),
        accepted_at=accepted_at,
    )
    delivered = run_async(_deliveries(repo_path, [rec.id]))
    if fmt == "json":
        payload = _decision_json(rec, signed, currency) | _delivery_json(delivered, rec.id)
        if issues:
            payload["linked_issues"] = issues
        emit_json({"query": decision_id, "decision": payload})
        return
    lines = _decision_header_lines(rec, signed, currency) + _decision_body_lines(rec)
    lines.extend(_issue_lines(issues))
    shown_line = _delivery_line(delivered, rec.id)
    if shown_line:
        lines.insert(lines.index(""), shown_line)
    console.print(Panel("\n".join(lines), title=f"Decision {rec.id[:8]}"))


async def _load_decision(repo_path: Path, decision_id: str):
    """The record *decision_id* names, its signature, its last grant time and
    the tracker issues its evidence commits link to.

    ``(None, None, None, [])`` when nothing resolves.
    """
    from repowise.core.persistence import get_decision, get_session
    from repowise.core.persistence.crud.authority import is_pinned, latest_acceptance
    from repowise.core.persistence.crud.decision_staleness import latest_grant_times
    from repowise.core.persistence.crud.issue_links import decision_issues
    from repowise.core.persistence.models import DecisionCandidateMeta

    async with _open_store(repo_path) as sf, get_session(sf) as session:
        full_id = await _resolve_decision_id(session, decision_id)
        rec = await get_decision(session, full_id) if full_id else None
        acceptance = await latest_acceptance(session, rec.id) if rec else None
        signed = _describe_signature(acceptance)
        if signed is not None:
            signed["pinned"] = await is_pinned(session, rec.id)
        if rec is not None and signed is None:
            # A candidate's dismissal is signed on its review row, not the log.
            signed = _describe_review(rec, await session.get(DecisionCandidateMeta, rec.id))
        if rec is None:
            return None, None, None, []
        grants = await latest_grant_times(session, rec.repository_id, [rec.id])
        issues = await decision_issues(
            session, rec.repository_id, {rec.id: _evidence_commits(rec)}
        )
        return rec, signed, grants.get(rec.id), issues.get(rec.id, [])


def _evidence_commits(rec) -> list:
    """The record's evidence commits, or none when the column does not parse."""
    try:
        commits = json.loads(rec.evidence_commits_json or "[]")
    except ValueError:
        return []
    return commits if isinstance(commits, list) else []


def _issue_lines(issues: list[dict[str, str]]) -> list[str]:
    """``Linked issues:`` and one line per issue, or nothing without a stored link."""
    if not issues:
        return []
    lines = ["[cyan]Linked issues:[/cyan]"]
    for issue in issues:
        facts = ", ".join(v for v in (issue.get("type"), issue.get("status")) if v)
        text = f"  - {issue['key']} ({facts})"
        if issue.get("title"):
            text += f": {issue['title']}"
        if issue.get("url"):
            text += f"  {issue['url']}"
        lines.append(escape(text))
    return lines


def _describe_review(rec, meta) -> dict[str, str] | None:
    """Who dismissed or deprecated a candidate, shaped like :func:`_describe_signature`."""
    if meta is None or not meta.dismissed_by or rec.status not in ("dismissed", "deprecated"):
        return None
    kind = meta.dismissed_by_kind or "unrecorded"
    session_id = meta.dismissed_session or ""
    return {
        "label": f"{meta.dismissed_by} ({kind})" + (f", session {session_id}" if session_id else ""),
        "verb": rec.status.capitalize(),
        "accepter": meta.dismissed_by,
        "kind": kind,
        "session": session_id,
        "action": rec.status,
    }


def _decision_json(rec, signed, currency) -> dict:
    return {
        "id": rec.id,
        "title": rec.title,
        "status": rec.status,
        "source": rec.source,
        "confidence": rec.confidence,
        "staleness_score": rec.staleness_score,
        "created_at": rec.created_at.isoformat() if rec.created_at else None,
        # Not "accepted_by": the same log records withdrawals.
        "signature": signed,
        "pinned": bool(signed and signed.get("pinned")),
        "currency": currency,
        "context": rec.context,
        "decision": rec.decision,
        "rationale": rec.rationale,
        "alternatives": json.loads(rec.alternatives_json),
        "consequences": json.loads(rec.consequences_json),
        # Unclipped: json is the record, the panel a summary.
        "affected_files": json.loads(rec.affected_files_json),
        "tags": json.loads(rec.tags_json),
        "evidence_file": rec.evidence_file,
        "evidence_line": rec.evidence_line,
        "evidence_commits": json.loads(rec.evidence_commits_json or "[]"),
    }


def _decision_header_lines(rec, signed, currency) -> list[str]:
    lines = [
        f"[bold]{rec.title}[/bold]",
        f"Status: {rec.status}  |  Source: {rec.source}  |  Confidence: {rec.confidence:.0%}",
        f"Staleness: {rec.staleness_score:.2f}",
    ]
    if currency:
        lines.append(f"[dim]{currency}[/dim]")
    # A candidate has no line at all; status already says so.
    if signed and signed.get("pinned"):
        lines.append("[bold]Pinned[/bold]: held as law; an agent asks a person before replacing it")
    if signed:
        lines.append(f"{signed['verb']} by: {signed['label']}")
        if signed.get("evidence"):
            lines.append(f"{signed['verb']} on: {', '.join(signed['evidence'])}")
    lines.append("")
    return lines


def _delivery_line(delivered, decision_id: str) -> str | None:
    """``Shown to agents: N times, last <date>``; None when no ledger was readable."""
    seen = (delivered or {}).get(decision_id)
    if seen is None:
        return None
    text = f"Shown to agents: {seen.count} time{'' if seen.count == 1 else 's'}"
    if seen.last_at:
        text += f", last {seen.last_at.date().isoformat()}"
    return text


def _decision_body_lines(rec) -> list[str]:
    """The record's prose and lists, each section only when it has content."""
    lines = [
        f"[cyan]{label}:[/cyan] {value}"
        for label, value in (
            ("Context", rec.context),
            ("Decision", rec.decision),
            ("Rationale", rec.rationale),
        )
        if value
    ]
    for heading, items in (
        ("Alternatives rejected", json.loads(rec.alternatives_json)),
        ("Consequences", json.loads(rec.consequences_json)),
    ):
        if items:
            lines.append(f"[cyan]{heading}:[/cyan]")
            lines.extend(f"  - {item}" for item in items)

    affected = json.loads(rec.affected_files_json)
    if affected:
        lines.append(f"[cyan]Affected files:[/cyan] {', '.join(affected[:10])}")

    tags = json.loads(rec.tags_json)
    if tags:
        lines.append(f"[cyan]Tags:[/cyan] {', '.join(tags)}")

    if rec.evidence_file:
        loc = rec.evidence_file
        if rec.evidence_line:
            loc += f":{rec.evidence_line}"
        lines.append(f"[cyan]Evidence:[/cyan] {loc}")
    commits = json.loads(rec.evidence_commits_json or "[]")
    if commits:
        lines.append(f"[cyan]Commits:[/cyan] {', '.join(commits)}")
    return lines


# ---------------------------------------------------------------------------
# decision confirm / dismiss
# ---------------------------------------------------------------------------


#: The remedy printed beside a refused acceptance, naming the flags that
#: supply what the contract found missing.
_ACCEPT_REMEDY = "Supply the missing parts with --decision, --reason, --scope or --evidence."
_ACCEPT_IDENTITY_REMEDY = "Name the signer with --as <name> or --agent <slug>."


#: Shown in place of the agent-acceptance remedy when approval mode refused it.
_APPROVAL_REMEDY = (
    "This repository requires a person to accept new decisions. Ask a person to run "
    "`repowise decision confirm`."
)


def _accept_remedy_for_blockers(blockers: list[str], *, approval: bool = False) -> str:
    """Return only the remedies that address the blockers in this refusal."""
    remedies = []
    if any(AGENT_ACCEPTANCE_DISABLED_BLOCKER in blocker for blocker in blockers):
        remedies.append(_APPROVAL_REMEDY if approval else AGENT_ACCEPTANCE_REMEDY)
    if NO_ACCEPTANCE_IDENTITY_BLOCKER in blockers:
        remedies.append(_ACCEPT_IDENTITY_REMEDY)
    if any(
        blocker
        in {
            NO_DECISION_BLOCKER,
            NO_RATIONALE_BLOCKER,
            NO_SCOPE_BLOCKER,
            NO_EVIDENCE_BLOCKER,
        }
        for blocker in blockers
    ):
        remedies.append(_ACCEPT_REMEDY)
    return " ".join(remedies)


@decision_group.command("confirm")
@click.argument("decision_ids", nargs=-1)
@click.option(
    "--decision", "decision_text", default="", help="What was chosen, if the record does not say."
)
@click.option("--reason", default="", help="Rationale, or why the constraint needs none.")
@click.option(
    "--scope",
    multiple=True,
    help="File or module this governs. Repeatable; replaces the proposed scope.",
)
@click.option(
    "--evidence",
    multiple=True,
    help="Commit, file or link the decision rests on. Repeatable.",
)
@click.option("--as", "accepter", default="", help="Record a different accepter identity.")
@_signing_options
@click.option(
    "--preview", is_flag=True, default=False, help="Report what each id would do, and write nothing."
)
@format_option()
def decision_confirm(
    decision_ids: tuple[str, ...],
    decision_text: str,
    reason: str,
    scope: tuple[str, ...],
    evidence: tuple[str, ...],
    accepter: str,
    agent: str,
    agent_session: str,
    preview: bool,
    fmt: str,
) -> None:
    """Put records in force, making them decisions that govern.

    Takes one id or many, and an optional repository path after them. This is
    the acceptance event, and it is the only thing that produces one:
    extraction, recurrence and confidence all stop at a candidate. Acceptance
    is refused rather than stored blank when the candidate carries no decision
    text, no reason, no scope or no evidence; ``--decision``, ``--reason``,
    ``--scope`` and ``--evidence`` supply what is missing, and correcting them
    here corrects the record too.
    A refused id does not stop the others, and the run exits non-zero if any
    were refused.

    ``--agent`` is how an agent signs as itself. Without it the acceptance is
    recorded as a person's, because without it the identity resolves to the
    repository's git name and a person's is what it would be. An agent's
    acceptance is refused where ``decision config agent-acceptance --off`` or
    ``decision config approval --on`` is set for this repository. When the
    record cites a commit that has not reached the default branch yet, an
    agent's acceptance is kept and the decision governs once that commit lands.
    """
    ids, path = _split_ids_and_path(decision_ids)
    _require_ids(ids, "accept", fmt)
    repo_path = _resolve_decision_repo(path, fmt)

    signer = _signer(agent, agent_session, accepter=accepter)
    policies = _load_policies(repo_path)
    granted = bool(agent) and all(policy.agent_grants for policy in policies)

    async def _accept(session, rec) -> dict | None:
        from repowise.cli.commands.decision_batch import _refuse_if_governing
        from repowise.core.persistence.crud.authority import accept_decision

        await _refuse_if_governing(session, rec)
        if agent and granted:
            held = await _hold_until_landed(session, rec)
            if held is not None:
                return held
        await accept_decision(
            session,
            rec,
            accepter=signer.name(repo_path, override=accepter),
            kind=signer.kind,
            accepter_session=signer.session,
            agent_acceptance=granted,
            reason=reason,
            scope=list(scope) or None,
            evidence=list(evidence) or None,
            decision=decision_text,
        )

    async def _hold_until_landed(session, rec) -> dict | None:
        # An agent's acceptance governs from the merge, never before it: a
        # record whose commits are still off the default branch is held, and
        # the landing pass on a later update accepts it signed as this agent.
        from repowise.core.analysis.decisions.landing import is_commit_ref
        from repowise.core.analysis.decisions.merge_accept import awaiting_landing
        from repowise.core.persistence.crud.authority import hold_decision

        commits = [e.strip() for e in evidence if is_commit_ref(e)]
        branch = awaiting_landing(repo_path, rec, commits)
        if not branch:
            return None
        await hold_decision(
            session,
            rec,
            agent=signer.agent,
            agent_session=signer.session,
            reason=reason,
            scope=list(scope) or None,
            commits=commits,
            decision=decision_text,
        )
        return {"action": "pending", "waits_for": branch}

    results = run_async(
        _review_batch(
            repo_path, ids, action="accepted", verb="accept", preview=preview, apply_one=_accept
        )
    )
    blockers = [
        blocker
        for result in results
        for blocker in result.get("blockers", [])
    ]
    remedy = _accept_remedy_for_blockers(
        blockers, approval=any(policy.require_approval for policy in policies)
    )
    if len(ids) > 1 or preview or fmt == "json":
        _emit_batch(results, "accepted", "accept", preview, fmt, remedy)
        return
    first = results[0]
    if first["ok"] and first.get("action") == "pending":
        console.print(
            f"[green]Decision {first['id'][:8]} recorded[/green] [dim](governs once its "
            f"commit lands on {first['waits_for']})[/dim]"
        )
        _print_note(first)
        return
    _emit_single(first, ids[0], "accept", fmt, "(governing)", remedy)


@decision_group.command("dismiss")
@click.argument("decision_ids", nargs=-1)
@click.option("--yes", "-y", is_flag=True, default=False, help="Skip the confirmation prompt.")
@click.option("--reason", default="", help="Why it was tombstoned.")
@click.option(
    "--force",
    is_flag=True,
    default=False,
    help="Retire a pinned decision. For a person only; an agent asks one first.",
)
@_signing_options
@click.option(
    "--preview", is_flag=True, default=False, help="Report what each id would do, and write nothing."
)
@format_option()
def decision_dismiss(
    decision_ids: tuple[str, ...],
    yes: bool,
    reason: str,
    force: bool,
    agent: str,
    agent_session: str,
    preview: bool,
    fmt: str,
) -> None:
    """Dismiss decisions (kept as tombstones; never re-proposed).

    Takes one id or many, and an optional repository path after them. A
    pinned decision is refused unless a person passes ``--force``.
    """
    ids, path = _split_ids_and_path(decision_ids)
    _require_ids(ids, "dismiss", fmt)
    repo_path = _resolve_decision_repo(path, fmt)
    signer = _signer(agent, agent_session)
    _refuse_agent_force(force, signer)

    if not _dismissal_confirmed(ids, yes=yes, preview=preview, fmt=fmt):
        console.print("[yellow]Cancelled.[/yellow]")
        return

    async def _dismiss(session, rec) -> None:
        from repowise.core.persistence.crud.authority import dismiss_candidate

        await dismiss_candidate(
            session,
            rec,
            reason=reason,
            accepter=signer.name(repo_path),
            kind=signer.kind,
            accepter_session=signer.session,
            force=force,
        )

    results = run_async(
        _review_batch(
            repo_path, ids, action="dismissed", verb="dismiss", preview=preview, apply_one=_dismiss
        )
    )
    if len(ids) > 1 or preview or fmt == "json":
        _emit_batch(results, "dismissed", "dismiss", preview, fmt)
        return
    _emit_single(
        results[0],
        ids[0],
        "dismiss",
        fmt,
        "[dim](kept as a tombstone; reindexing will not re-propose it)[/dim]",
        "",
    )


def _refuse_agent_force(force: bool, signer: _Signer) -> None:
    """``--force`` retires a pinned decision, which is a person's call, never an agent's."""
    if force and signer.agent:
        refusal = reasoned_error(
            "--force is for a person: a pinned decision is replaced only by one. "
            "Ask them, or have them unpin it with `repowise decision unpin <id>`.",
            reason="agent_cannot_force",
        )
        # The next step is a person's, so an agent hands it over, not retries.
        refusal.exit_code = EXIT_NEEDS_HUMAN
        raise refusal


def _dismissal_confirmed(ids: list[str], *, yes: bool, preview: bool, fmt: str) -> bool:
    """Ask before dismissing, unless ``--yes``, ``--preview`` or json skips the prompt.

    A machine-readable invocation is non-interactive by construction, so a
    prompt there would read EOF and abort a scripted dismissal.
    """
    if yes or preview or fmt == "json":
        return True
    subject = ids[0][:8] if len(ids) == 1 else f"{len(ids)} decisions"
    return click.confirm(f"Dismiss {subject}?")


# ---------------------------------------------------------------------------
# decision deprecate
# ---------------------------------------------------------------------------


@decision_group.command("deprecate")
@click.argument("decision_id")
@click.argument("path", required=False, default=None)
@click.option("--superseded-by", default=None, help="ID of the decision that replaces this one.")
@click.option("--reason", default="", help="Why it was retired.")
@click.option(
    "--force",
    is_flag=True,
    default=False,
    help="Retire a pinned decision. For a person only; an agent asks one first.",
)
@_signing_options
@click.option(
    "--preview", is_flag=True, default=False, help="Report what it would do, and write nothing."
)
@format_option()
def decision_deprecate(
    decision_id: str,
    path: str | None,
    superseded_by: str | None,
    reason: str,
    force: bool,
    agent: str,
    agent_session: str,
    preview: bool,
    fmt: str,
) -> None:
    """Retire a decision, optionally naming the one that replaces it.

    With ``--superseded-by`` this writes an explicit lineage edge; the retired
    id keeps naming its own record. Similarity never writes an edge: one exists
    because somebody named the successor. A pinned decision is refused unless
    a person passes ``--force``: an agent asks first.
    """
    from repowise.cli.commands.decision_batch import _RefusedError

    repo_path = _resolve_decision_repo(path, fmt)
    signer = _signer(agent, agent_session)
    _refuse_agent_force(force, signer)
    if superseded_by:
        superseded_by = run_async(_expand_ref(repo_path, superseded_by))

    async def _deprecate(session, rec) -> None:
        successor = await _resolve_decision_id(session, superseded_by) if superseded_by else None
        if superseded_by and successor is None:
            raise _RefusedError("decision_not_found", f"Unknown successor: {superseded_by}")
        await _retire(
            session, rec, successor, signer=signer, repo_path=repo_path, reason=reason, force=force
        )

    results = run_async(
        _review_batch(
            repo_path,
            [decision_id],
            action="deprecated",
            verb="deprecate",
            preview=preview,
            apply_one=_deprecate,
        )
    )
    if preview or fmt == "json":
        _emit_batch(results, "deprecated", "deprecate", preview, fmt)
        return
    _emit_single(results[0], decision_id, "deprecate", fmt, "", "")


async def _retire(
    session, rec, successor, *, signer: _Signer, repo_path: Path, reason: str, force: bool
) -> None:
    """Supersede an accepted record, or mark any other one deprecated."""
    from repowise.cli.commands.decision_batch import _RefusedError
    from repowise.core.persistence.crud.authority import (
        AcceptanceRefusedError,
        deprecate_decision,
        is_accepted,
        supersede_decision,
    )

    if successor and await is_accepted(session, rec.id):
        try:
            await supersede_decision(
                session,
                rec,
                successor_id=successor,
                accepter=signer.name(repo_path),
                kind=signer.kind,
                accepter_session=signer.session,
                note=reason,
                force=force,
            )
        except AcceptanceRefusedError:
            raise
        except ValueError as exc:
            raise _RefusedError("supersede_refused", str(exc)) from exc
        return
    # An accepted record logs the withdrawal as ``deprecated``; a candidate,
    # which has no authority to withdraw, only moves status.
    await deprecate_decision(
        session,
        rec,
        reason=reason,
        accepter=signer.name(repo_path),
        kind=signer.kind,
        accepter_session=signer.session,
        force=force,
    )
    if successor:
        rec.superseded_by = successor


# ---------------------------------------------------------------------------
# decision health
# ---------------------------------------------------------------------------


@decision_group.command("health")
@click.argument("path", required=False, default=None)
@format_option()
def decision_health(path: str | None, fmt: str) -> None:
    """Show decision health: stale decisions, proposed, ungoverned hotspots."""
    repo_path = _resolve_decision_repo(path, fmt)
    health = run_async(_query_health(repo_path))

    if fmt == "json":
        # The table caps each list (5 stale, 10 hotspots, 5 proposed) to keep
        # the report short; json carries them whole.
        emit_json(
            {
                "repo": str(repo_path),
                "summary": health["summary"],
                "stale_decisions": [
                    {"id": d.id, "title": d.title, "staleness_score": d.staleness_score}
                    for d in health["stale_decisions"]
                ],
                "ungoverned_hotspots": list(health["ungoverned_hotspots"]),
                "proposed_awaiting_review": [
                    {"id": d.id, "title": d.title, "source": d.source}
                    for d in health["proposed_awaiting_review"]
                ],
            }
        )
        return

    console.print("[bold]Decision Health[/bold]\n")
    _print_health_summary(health["summary"])
    _print_health_lists(health)


async def _query_health(repo_path: Path) -> dict:
    from repowise.core.persistence import (
        get_decision_health_summary,
        get_session,
        upsert_repository,
    )

    async with _open_store(repo_path) as sf, get_session(sf) as session:
        repo = await upsert_repository(session, name=repo_path.name, local_path=str(repo_path))
        return await get_decision_health_summary(session, repo.id)


def _print_health_summary(summary: dict) -> None:
    stats_table = Table(show_header=False, box=None)
    stats_table.add_column("Metric", style="cyan")
    stats_table.add_column("Value", justify="right")
    stats_table.add_row("Active decisions", str(summary.get("active", 0)))
    stats_table.add_row("Background (not in force)", str(summary.get("proposed", 0)))
    stats_table.add_row("Stale decisions", f"[red]{summary.get('stale', 0)}[/red]")
    unscoped = summary.get("unscoped", 0)
    if unscoped:
        # Not folded into "stale": these were never checked, which is a
        # different thing from checked and found to have drifted.
        stats_table.add_row("Unscoped (cannot be checked)", f"[yellow]{unscoped}[/yellow]")
    stats_table.add_row("Deprecated", str(summary.get("deprecated", 0)))
    console.print(stats_table)


def _stale_reason(d) -> str:
    """Why a decision reads stale: what left its rule, else how much of its code moved."""
    if getattr(d, "rule_check", None) == RULE_DRIFTED:
        return f"rule changed: {rule_drift_reason(d.rule_check_basis)}"
    return f"staleness: {d.staleness_score:.2f}"


def _print_health_lists(health: dict) -> None:
    """Stale, ungoverned and proposed, each capped so the report stays short."""
    _print_capped(
        "red",
        "Stale decisions",
        health["stale_decisions"],
        5,
        lambda d: f"{d.id[:8]}  {escape(d.title)}  ({escape(_stale_reason(d))})",
    )
    _print_capped("yellow", "Ungoverned hotspots", health["ungoverned_hotspots"], 10, str)
    _print_capped(
        "dim",
        "Background records (not in force)",
        health["proposed_awaiting_review"],
        5,
        lambda d: f"{d.id[:8]}  {escape(d.title)}  (source: {d.source})",
    )


def _print_capped(color: str, heading: str, items: list, cap: int, line) -> None:
    """A headed list with its full count, showing the first *cap* items."""
    if not items:
        return
    console.print(f"\n[{color}]{heading} ({len(items)}):[/{color}]")
    for item in items[:cap]:
        console.print(f"  {line(item)}")
