"""``repowise expand`` — restore content behind an omission marker."""

from __future__ import annotations

import sys
from pathlib import Path

import click

from repowise.cli.errors import failed_exit, with_reason
from repowise.cli.helpers import find_repowise_repo_root


@click.command(
    "expand",
    short_help="Print the full content behind a [repowise#<ref>] omission marker.",
)
@click.argument("ref")
@click.option(
    "--query",
    "-q",
    default=None,
    help="Return only the lines matching this regex (or substring).",
)
def expand_command(ref: str, query: str | None) -> None:
    """Restore the original output referenced by an omission marker.

    REF is the 12-hex id from a ``[repowise#<ref>: ...]`` marker emitted by
    ``repowise distill``. Looks in the current repo's store first, then the
    user-level fallback store.
    """
    from repowise.core.distill.markers import normalize_ref
    from repowise.core.distill.store import OmissionStore

    normalized = normalize_ref(ref)
    if normalized is None:
        # A mis-invocation, so a usage error (exit 2, as before).
        raise with_reason(
            click.BadParameter(
                f"{ref!r} is not an omission ref. Pass the 12 hex characters after "
                "'repowise#' in a [repowise#<ref>: ...] marker.",
                param_hint="REF",
            ),
            "invalid_args",
        )
    ref = normalized

    for db_path in _candidate_stores():
        if not db_path.exists():
            continue
        store = OmissionStore(db_path)
        try:
            content = store.get(ref, query=query)
        finally:
            store.close()
        if content is not None:
            _echo_safely(content)
            return

    click.echo(
        f"No stored output for {ref}: it expired, was pruned, or was stored from another "
        "repository (run expand there).\nNext: run the original command again.",
        err=True,
    )
    raise failed_exit("not_found")


def _candidate_stores() -> list[Path]:
    """Repo-local store first, then the home fallback, deduplicated."""
    paths = []
    repo_root = find_repowise_repo_root()
    if repo_root is not None:
        paths.append(default_store_path_for(repo_root))
    home_store = default_store_path_for(Path.home())
    if home_store not in paths:
        paths.append(home_store)
    return paths


def default_store_path_for(root: Path) -> Path:
    from repowise.core.distill.store import OMISSIONS_DB_FILENAME, OMISSIONS_DIRNAME

    return root / ".repowise" / OMISSIONS_DIRNAME / OMISSIONS_DB_FILENAME


def _echo_safely(text: str) -> None:
    # Bytes, not click.echo: in a pipe that drops colour codes, and on Windows it
    # turns every newline into two characters.
    sys.stdout.flush()
    sys.stdout.buffer.write(text.encode("utf-8", errors="replace"))
    if not text.endswith("\n"):
        sys.stdout.buffer.write(b"\n")
    sys.stdout.buffer.flush()
