"""``repowise security dismiss`` and ``repowise security dismissals``.

Writes and reads ``.repowise/security-dismissals.yaml``
(:mod:`repowise.core.analysis.security.dismissals`): a finding dismissed with a
reason, a note, who and when, and an expiry. ``security check`` applies the
file; these commands write it, list it, fail a scheduled job on an expired
entry, prune expired entries and confirm an agent's proposal.
"""

from __future__ import annotations

import os
import re
import subprocess
from datetime import date, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import click
from rich.markup import escape

from repowise.cli.ci import EXIT_GATE_FAILED, CannotEvaluateError, cannot_evaluate, repo_root
from repowise.cli.errors import reasoned_error
from repowise.cli.exit_codes import EXIT_NEEDS_HUMAN, IntendedExit
from repowise.cli.helpers import console
from repowise.cli.output import emit_json, format_option
from repowise.core.analysis.security.dismissals import REASONS

if TYPE_CHECKING:
    from repowise.core.analysis.security.dismissals import Dismissal

_RELATIVE_EXPIRY = re.compile(r"(\d{1,4})d")
_HEX = re.compile(r"[0-9a-f]{4,32}")


def _root(repo: str | None) -> Path:
    try:
        return repo_root(repo)
    except CannotEvaluateError as exc:
        raise reasoned_error(str(exc), reason="not_a_git_repository") from exc


def _load(root: Path) -> tuple[list[Dismissal], str]:
    from repowise.core.analysis.security.dismissals import DismissalsError, load_dismissals

    try:
        return load_dismissals(root)
    except (DismissalsError, OSError) as exc:
        raise reasoned_error(str(exc), reason="dismissals_invalid") from exc


def _write(root: Path, dismissals: list[Dismissal], raw: str) -> None:
    from repowise.core.analysis.security.dismissals import DismissalsError, write_dismissals

    try:
        write_dismissals(root, dismissals, expected_raw=raw)
    except (DismissalsError, OSError) as exc:
        raise reasoned_error(str(exc), reason="write_failed") from exc


def _identity(root: Path) -> str:
    """``name <email>`` from git, the name the dismissal's commit will carry."""
    from repowise.core.analysis.decisions.accepter import resolve_accepter

    name = resolve_accepter(root)
    try:
        email = subprocess.run(
            ["git", "config", "user.email"],
            cwd=root,
            capture_output=True,
            stdin=subprocess.DEVNULL,
            text=True,
            timeout=5,
            check=False,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        email = ""
    return f"{name} <{email}>" if email else name


def _agent_client() -> str:
    """The coding agent running this command, or ``""`` for a person.

    Defence in depth only: an agent's dismissal is written as a proposal, and
    the real control is the reviewed diff of the committed file.
    """
    from repowise.core.platform.telemetry import detect_client

    client = detect_client()
    if client in ("claude_code", "codex"):
        return client
    return "cursor" if os.environ.get("CURSOR_AGENT") else ""


def _expiry(value: str | None) -> date | None:
    from repowise.core.analysis.security.dismissals import today_utc

    if not value:
        return None
    if match := _RELATIVE_EXPIRY.fullmatch(value.strip()):
        return today_utc() + timedelta(days=int(match.group(1)))
    try:
        return date.fromisoformat(value.strip())
    except ValueError as exc:
        raise reasoned_error(
            f"--expires takes a date (YYYY-MM-DD) or a number of days (90d), got {value!r}.",
            reason="invalid_args",
        ) from exc


def _resolve(root: Path, finding: str, kind: str | None, file: str | None) -> dict:
    """The gate row *finding* (a fingerprint or a unique prefix of one) names."""
    from repowise.core.analysis.security_gate import tree_findings

    prefix = finding.strip().lower()
    if not _HEX.fullmatch(prefix):
        raise reasoned_error(
            f"{finding!r} is not a finding id: give the id security check prints, "
            "or its full fingerprint.",
            reason="invalid_args",
        )
    rows = tree_findings(str(root), prefix, patterns=_patterns(root))
    found = {r["fingerprint"]: r for r in rows}
    if len(found) == 1:
        return next(iter(found.values()))
    if len(found) > 1:
        listed = ", ".join(f"{fp[:12]} ({r['kind']} at {r['file_path']})" for fp, r in found.items())
        raise reasoned_error(
            f"{finding} matches {len(found)} findings: {listed}. Give more of the id.",
            reason="ambiguous_id",
        )
    if len(prefix) == 32 and kind and file:
        # A secret committed inside a change and gone from the head. Its
        # severity is unknown here, so it is held to the high rules.
        return {"fingerprint": prefix, "kind": kind, "file_path": file, "severity": "high"}
    raise reasoned_error(
        f"No finding with id {finding} in the working tree.",
        reason="not_found",
        next_step=(
            "for a secret only in the change's history, pass its full fingerprint "
            "with --kind and --file, as security check --format json lists it"
        ),
    )


def _patterns(root: Path) -> tuple:
    from repowise.core.analysis.security_gate import custom_patterns
    from repowise.core.repo_config import RepoConfigError, load_repo_config

    try:
        return custom_patterns(load_repo_config(root))[0]
    except (RepoConfigError, OSError):
        return ()


def _ignored_by_git(root: Path, path: Path) -> bool:
    try:
        return (
            subprocess.run(
                ["git", "check-ignore", "-q", str(path)],
                cwd=root,
                capture_output=True,
                stdin=subprocess.DEVNULL,
                timeout=5,
                check=False,
            ).returncode
            == 0
        )
    except (OSError, subprocess.SubprocessError):
        return False


@click.command("dismiss")
@click.argument("finding", required=False)
@click.option(
    "--reason",
    type=click.Choice(REASONS),
    required=True,
    help="false_positive, test_fixture, accepted_risk (needs --expires) or revoked.",
)
@click.option("--note", default="", help="Why, in a sentence. Required for a high finding.")
@click.option(
    "--expires",
    default=None,
    help="When the dismissal stops applying: YYYY-MM-DD or a number of days (90d). "
    "Required for accepted_risk, at most a year out.",
)
@click.option(
    "--paths",
    "globs",
    multiple=True,
    help="Instead of one finding: a path glob (repeatable), with --kinds.",
)
@click.option("--kinds", multiple=True, help="The kinds to dismiss under --paths (repeatable).")
@click.option("--kind", default=None, help="A finding only in the change's history: its kind.")
@click.option("--file", default=None, help="A finding only in the change's history: its file.")
@click.option("--path", "repo", default=None, help="A path inside the repository (defaults to cwd).")
def security_dismiss(
    finding: str | None,
    reason: str,
    note: str,
    expires: str | None,
    globs: tuple[str, ...],
    kinds: tuple[str, ...],
    kind: str | None,
    file: str | None,
    repo: str | None,
) -> None:
    """Dismiss a security finding in .repowise/security-dismissals.yaml.

    FINDING is the id ``security check`` prints (a unique prefix of the
    fingerprint). The entry records the reason, the note, your git identity,
    today's date and the expiry, and the gate lists the finding as dismissed
    from then on. Commit the file with the change: reviewers see the dismissal
    in the diff. Run by a coding agent, the entry is a proposal that silences
    nothing until a person confirms it.

    Examples:

        repowise security dismiss c4e2a810 --reason false_positive --note "Constant input."
        repowise security dismiss 3f9c0b1e --reason revoked --note "Rotated 2026-12-10."
        repowise security dismiss --paths "examples/**" --kinds sql_fstring \\
            --reason accepted_risk --note "Sample apps." --expires 180d
    """
    from repowise.core.analysis.security.dismissals import dismissals_path

    if bool(finding) == bool(globs) or (kinds and not globs):
        raise reasoned_error(
            "Name one finding, or give --paths with --kinds.", reason="invalid_args"
        )
    root = _root(repo)
    existing, raw = _load(root)
    row = _resolve(root, finding, kind, file) if finding else None
    agent = _agent_client()
    d = _new_dismissal(root, row, agent, reason, note, expires, globs, kinds)
    _refuse_broken(d, row)
    _warn_test_fixture(d)
    _write(root, [*(e for e in existing if e.id != d.id), d], raw)
    _report_written(root, d, row, agent, ignored=_ignored_by_git(root, dismissals_path(root)))


def _new_dismissal(
    root: Path,
    row: dict | None,
    agent: str,
    reason: str,
    note: str,
    expires: str | None,
    globs: tuple[str, ...],
    kinds: tuple[str, ...],
) -> Dismissal:
    """The entry ``dismiss`` writes: one finding (*row*) or *kinds* under *globs*."""
    from repowise.core.analysis.security.dismissals import Dismissal, today_utc

    scope = {"paths": tuple(globs), "kinds": tuple(kinds)}
    if row:
        scope = {"fingerprint": row["fingerprint"], "kind": row["kind"], "path": row["file_path"]}
    signer = {"proposed_by": f"agent:{agent}"} if agent else {"dismissed_by": _identity(root)}
    return Dismissal(
        reason=reason,
        note=note.strip(),
        dismissed_at=today_utc(),
        expires=_expiry(expires),
        **scope,
        **signer,
    )


def _refuse_broken(d: Dismissal, row: dict | None) -> None:
    """Refuse an entry that breaks a rule, or could not silence the finding it names."""
    problems = d.problems()
    if row and (blocked := d.blocks(row)):
        problems.append(f"This dismissal {blocked}.")
    if problems:
        raise reasoned_error("Refused: " + " ".join(problems), reason="dismissal_refused")


def _warn_test_fixture(d: Dismissal) -> None:
    from repowise.core.code_origin import path_origin

    if d.reason == "test_fixture" and d.path and path_origin(d.path) == "production":
        console.print(
            f"[yellow]{escape(d.path)} reads as production code, not a test or sample; "
            "check test_fixture is the right reason.[/yellow]"
        )


def _report_written(root: Path, d: Dismissal, row: dict | None, agent: str, *, ignored: bool) -> None:
    where = d.scope_label()
    if row and row.get("line_number"):
        where = f"{d.kind} at {row['file_path']}:{row['line_number']}"
    until = f" until {d.expires.isoformat()}" if d.expires else ""
    if agent:
        console.print(
            f"Proposed dismissing {escape(where)} as {d.reason}{until} ({d.id}). "
            "A proposal silences nothing until a person confirms it:\n"
            f"  repowise security dismissals confirm {d.id}"
        )
    else:
        console.print(f"Dismissed {escape(where)} as {d.reason}{until} ({d.id}).")
    console.print("Wrote .repowise/security-dismissals.yaml. Commit it with the change.")
    if ignored:
        console.print(
            "[yellow].repowise/security-dismissals.yaml is ignored by git here; un-ignore it "
            "so CI and reviewers see it.[/yellow]"
        )


def _target(func: Any) -> Any:
    """``--path`` and ``--format``, as every dismissals subcommand takes them."""
    func = format_option(help="Output format.")(func)
    return click.option(
        "--path", "repo", default=None, help="A path inside the repository (defaults to cwd)."
    )(func)


@click.group("dismissals", invoke_without_command=True)
@click.pass_context
def security_dismissals(ctx: click.Context) -> None:
    """The dismissals in .repowise/security-dismissals.yaml: list, check, prune, confirm.

    With no subcommand, lists them.
    """
    if ctx.invoked_subcommand is None:
        _list(None, "table")


def _state(d: Dismissal, today: date) -> str:
    if d.proposal:
        return "proposed"
    return "expired" if d.expired(today) else "active"


def _list(repo: str | None, fmt: str) -> None:
    from repowise.core.analysis.security.dismissals import today_utc

    root = _root(repo)
    dismissals, _ = _load(root)
    today = today_utc()
    if fmt == "json":
        emit_json(
            {
                "dismissals": [
                    {**_json_safe(d.to_mapping()), "state": _state(d, today)} for d in dismissals
                ]
            }
        )
        return
    if not dismissals:
        console.print("No dismissals in .repowise/security-dismissals.yaml.")
        return
    from rich.table import Table

    table = Table(show_edge=False, pad_edge=False)
    for column in ("Id", "Scope", "Reason", "By", "At", "Expires", "State"):
        table.add_column(column)
    for d in dismissals:
        table.add_row(
            d.id,
            escape(d.scope_label()),
            d.reason,
            escape(d.dismissed_by or d.proposed_by),
            d.dismissed_at.isoformat() if d.dismissed_at else "",
            d.expires.isoformat() if d.expires else "",
            _state(d, today),
        )
    console.print(table)


def _json_safe(mapping: dict[str, Any]) -> dict[str, Any]:
    return {k: v.isoformat() if isinstance(v, date) else v for k, v in mapping.items()}


@security_dismissals.command("list")
@_target
def dismissals_list(repo: str | None, fmt: str) -> None:
    """List every dismissal with its scope, reason, author, dates and state."""
    _list(repo, fmt)


@security_dismissals.command("check")
@_target
def dismissals_check(repo: str | None, fmt: str) -> None:
    """Exit 1 when any dismissal has expired, for a scheduled CI job; 2 when the file is invalid."""
    from repowise.core.analysis.security.dismissals import (
        DismissalsError,
        load_dismissals,
        today_utc,
    )

    try:
        dismissals, _ = load_dismissals(_root(repo))
    except (DismissalsError, OSError) as exc:
        cannot_evaluate(fmt, "dismissals_invalid", str(exc))
    today = today_utc()
    expired = [d for d in dismissals if not d.proposal and d.expired(today)]
    proposed = [d for d in dismissals if d.proposal]
    if fmt == "json":
        emit_json(
            {
                "passed": not expired,
                "dismissals": len(dismissals),
                "expired": [_json_safe(d.to_mapping()) for d in expired],
                "proposed": [_json_safe(d.to_mapping()) for d in proposed],
            }
        )
    else:
        _print_check(len(dismissals), expired, proposed)
    if expired:
        raise IntendedExit(EXIT_GATE_FAILED, "check_failed")


def _print_check(total: int, expired: list[Dismissal], proposed: list[Dismissal]) -> None:
    for d in expired:
        console.print(
            f"[red]expired[/red] {d.id} {escape(d.scope_label())} on {d.expires} "
            f"({d.reason}, by {escape(d.dismissed_by)})"
        )
    if proposed:
        console.print(
            f"{len(proposed)} proposal(s) waiting for a person: "
            "repowise security dismissals confirm <id>"
        )
    if expired:
        console.print(
            f"{len(expired)} of {total} dismissal(s) expired. Fix the finding, dismiss it "
            "again with a new expiry, or drop the entry with repowise security dismissals prune."
        )
    else:
        console.print(f"{total} dismissal(s), none expired.")


@security_dismissals.command("prune")
@_target
def dismissals_prune(repo: str | None, fmt: str) -> None:
    """Remove expired dismissals from the file."""
    from repowise.core.analysis.security.dismissals import today_utc

    root = _root(repo)
    dismissals, raw = _load(root)
    today = today_utc()
    keep = [d for d in dismissals if not d.expired(today)]
    pruned = len(dismissals) - len(keep)
    if pruned:
        _write(root, keep, raw)
    if fmt == "json":
        emit_json({"pruned": pruned, "remaining": len(keep)})
        return
    console.print(f"Removed {pruned} expired dismissal(s); {len(keep)} remain.")


def _one(dismissals: list[Dismissal], dismissal_id: str) -> Dismissal:
    """The entry *dismissal_id* (``d-`` optional, a unique prefix) names."""
    wanted = dismissal_id.strip().lower()
    wanted = wanted if wanted.startswith("d-") else f"d-{wanted}"
    matches = [d for d in dismissals if d.id.startswith(wanted)]
    if len(matches) != 1:
        raise reasoned_error(
            f"{dismissal_id} matches {len(matches)} dismissals. Give one id from "
            "repowise security dismissals list.",
            reason="ambiguous_id" if matches else "not_found",
        )
    return matches[0]


@security_dismissals.command("confirm")
@click.argument("dismissal_id")
@click.option("--path", "repo", default=None, help="A path inside the repository (defaults to cwd).")
def dismissals_confirm(dismissal_id: str, repo: str | None) -> None:
    """Turn an agent's proposal into a dismissal, signed with your git identity."""
    from dataclasses import replace

    from repowise.core.analysis.security.dismissals import today_utc

    if agent := _agent_client():
        refusal = reasoned_error(
            f"Confirming a dismissal is a person's call, and this is {agent}. "
            f"Ask them to run: repowise security dismissals confirm {dismissal_id}",
            reason="agent_cannot_confirm",
        )
        refusal.exit_code = EXIT_NEEDS_HUMAN
        raise refusal
    root = _root(repo)
    dismissals, raw = _load(root)
    target = _one(dismissals, dismissal_id)
    if not target.proposal:
        console.print(f"{target.id} is already confirmed.")
        return
    confirmed = replace(target, dismissed_by=_identity(root), dismissed_at=today_utc())
    if problems := confirmed.problems():
        raise reasoned_error("Refused: " + " ".join(problems), reason="dismissal_refused")
    _write(root, [confirmed if d.id == target.id else d for d in dismissals], raw)
    console.print(
        f"Confirmed {target.id} ({escape(target.scope_label())}, {target.reason}). "
        "Commit .repowise/security-dismissals.yaml."
    )
