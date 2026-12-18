"""``repowise report remediation`` - a sized, grouped remediation backlog.

Reads the index only (no LLM, no network, no writes). Over a workspace it
covers every member, or the one ``--repo`` names. JSON is the canonical
document; every other format renders that document, and ``--from`` renders
an existing one with no index at all. The sizing profile and the brand file
are passed by path and never read from ``.repowise/config.yaml``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import click

from repowise.cli.commands.report_assessment_cmd import warn_failed_sections
from repowise.cli.errors import reasoned_error
from repowise.cli.helpers import (
    cross_repo_cut_inputs,
    err_console,
    resolve_command_target,
    run_async,
    silence_logs_for_machine_output_until_close,
)

_FILE = click.Path(exists=True, dir_okay=False, path_type=Path)


def _renderer(fmt: str) -> Any:
    from repowise.core.report.remediation.seams import remediation_renderers

    available = dict(remediation_renderers.all())
    if fmt not in available:
        raise click.BadParameter(
            f"unknown format {fmt!r}; available: {', '.join(available)}", param_hint="--format"
        )
    return available[fmt]


def _read_document(path: Path, flag: str) -> dict[str, Any]:
    """A remediation document from *path*; a usage error when it is not one."""
    from repowise.core.report.remediation.build import check_document

    try:
        document = json.loads(path.read_text(encoding="utf-8"))
        check_document(document)
    except (OSError, ValueError) as exc:  # RemediationError and JSON errors are ValueErrors
        raise click.BadParameter(f"{path.name}: {exc}", param_hint=flag) from exc
    return document


def _check_sizer(sizer: str | None, sizing: Path | None) -> None:
    """Fail early, as a usage error, on an unknown sizer or a profile it cannot load."""
    from repowise.core.report.remediation.build import RemediationError, load_profile

    hint = "--sizer" if sizer else "--sizing"
    try:
        load_profile(sizer, sizing)
    except KeyError as exc:
        raise click.BadParameter(str(exc.args[0]), param_hint=hint) from exc
    except RemediationError as exc:
        raise click.BadParameter(str(exc), param_hint="--sizing") from exc


def _build(target: Any, **options: Any) -> dict[str, Any]:
    from repowise.cli.commands.report_assessment_cmd import _scope
    from repowise.core.persistence.database import get_configured_db_url
    from repowise.core.report.remediation.build import RemediationError, build_remediation
    from repowise.core.workspace.registry import repo_db_path

    repos, scope = _scope(target)
    if scope["kind"] == "repo" and not repo_db_path(repos[0][1]).is_file():
        # Ceiling: members are read from their own wiki.db, as `report estate` reads them.
        # Reading a shared database needs the workspace store opener to resolve it too.
        if get_configured_db_url() is not None:
            raise reasoned_error(
                f"No .repowise/wiki.db in {repos[0][1]}. `report remediation` reads a repo's own "
                "index, not the database REPOWISE_DB_URL names.",
                reason="no_index",
            )
        raise reasoned_error(
            f"No index for {repos[0][1]}. Run `repowise init` there first.", reason="no_index"
        )
    # Dead code another member uses is cut, as the assessment report cuts it.
    contexts = {
        root: {"cross_repo": cross_repo_cut_inputs(root, target.ws_root)} for _, root in repos
    }
    try:
        return run_async(build_remediation(repos, scope, contexts=contexts, **options))
    except RemediationError as exc:
        raise reasoned_error(str(exc), reason="invalid_document") from exc


def _check_from(from_path: Path | None, *building: Any) -> None:
    """``--from`` renders a finished document: the options that build one cannot apply."""
    if from_path is not None and any(building):
        raise click.UsageError(
            "--from renders an existing document: PATH, --baseline, --sizing, --sizer and "
            "--include-observations only apply when building one."
        )


def _emit(output: str | bytes, fmt: str, out_path: Path | None) -> None:
    if isinstance(output, bytes):
        if out_path is None:
            raise click.UsageError(f"--format {fmt} writes a binary file: give --out FILE.")
        out_path.write_bytes(output)
    elif out_path is not None:
        out_path.write_text(output, encoding="utf-8", newline="\n")
    else:
        click.echo(output, nl=False)
        return
    err_console.print(f"Wrote {fmt} remediation report to {out_path}")


@click.command("remediation")
@click.argument("path", required=False, type=click.Path(exists=True, file_okay=False))
@click.option("--workspace", "workspace_flag", is_flag=True, help="Cover every workspace repo.")
@click.option("--no-workspace", is_flag=True, help="Force single-repo mode.")
@click.option("--repo", "repo_alias", default=None, help="Workspace repo alias to cover.")
@click.option(
    "--format",
    "fmt",
    default="markdown",
    show_default=True,
    help="Renderer: json, markdown or csv (or one a plugin registers, such as docx).",
)
@click.option(
    "--out", "out_path", type=click.Path(dir_okay=False, path_type=Path), help="Write to this file."
)
@click.option(
    "--baseline", type=_FILE, help="An earlier remediation JSON: report progress against it."
)
@click.option("--sizing", type=_FILE, help="Sizing profile YAML, handed to the sizer.")
@click.option("--sizer", default=None, help="Sizer name (default: the profile's, else buckets).")
@click.option("--brand", type=_FILE, help="Brand profile YAML, handed to the renderer.")
@click.option("--client", default=None, help="Client name printed on the cover.")
@click.option(
    "--include-observations", is_flag=True, help="List unsized observations, not only counts."
)
@click.option(
    "--from",
    "from_path",
    type=_FILE,
    help="Render this remediation JSON instead of building one (no index needed).",
)
def remediation_command(
    path: str | None,
    workspace_flag: bool,
    no_workspace: bool,
    repo_alias: str | None,
    fmt: str,
    out_path: Path | None,
    baseline: Path | None,
    sizing: Path | None,
    sizer: str | None,
    brand: Path | None,
    client: str | None,
    include_observations: bool,
    from_path: Path | None,
) -> None:
    """Remediation report: units of work from stored findings, grouped into work
    packages with dependencies, quick wins, a phased roadmap and the estate
    portfolio, sized in size points (or hours with a sizer plugin)."""
    if out_path is None:
        silence_logs_for_machine_output_until_close()  # stdout carries only the report
    render = _renderer(fmt)
    _check_from(from_path, path, baseline, sizing, sizer, include_observations)
    if from_path is not None:
        document = _read_document(from_path, "--from")
        if client is not None:
            document["client"] = client
    else:
        _check_sizer(sizer, sizing)
        target = resolve_command_target(
            path=path,
            workspace_flag=workspace_flag,
            no_workspace_flag=no_workspace,
            repo_alias=repo_alias,
        )
        target.notice(err_console, command="report remediation")
        document = _build(
            target,
            sizer=sizer,
            sizing=sizing,
            client=client,
            include_observations=include_observations,
            baseline=_read_document(baseline, "--baseline") if baseline else None,
        )
    _emit(render(document, {"brand": brand}), fmt, out_path)
    warn_failed_sections(document)
