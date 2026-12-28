"""The evidence rows: is coverage and runtime evidence stored, and is it fresh?

One row per kind, read through the same freshness block ``status --format
json`` prints. Neither row warns: evidence goes stale with every commit, and
the Do next list asks for a refresh once it is old enough. An absent or stale
row names the setup command that collects it.
"""

from __future__ import annotations

from .._types import DoctorCheck, _check
from .context import CheckContext


def _row(block: dict, kind: str, name: str, *, check_id: str) -> DoctorCheck:
    from repowise.cli.commands._evidence_freshness import SETUP, freshness_words

    entry = block[kind]
    fix = SETUP[kind] if entry["freshness"] == "stale" or not entry["present"] else None
    words = freshness_words(entry, block["reference_commit"])
    return _check(
        name, True, f"{words}; run {fix}" if fix else words, check_id=check_id, fix=fix, data=entry
    )


def evidence_rows(ctx: CheckContext) -> list[DoctorCheck]:
    """Coverage and runtime evidence: present or absent, commit, age, stale."""
    from repowise.cli.commands._evidence_freshness import stored_freshness
    from repowise.cli.helpers import StaleIndexError
    from repowise.core.damaged_index import damaged_index
    from repowise.core.evidence.setup import UPDATE_COMMAND

    try:
        block = stored_freshness(ctx.repo_path)
    except Exception as exc:
        if damaged_index(exc):
            return []  # the database row says it, with the way out
        stale = isinstance(exc, StaleIndexError)
        return [
            _check(
                "Evidence freshness",
                True,
                f"Could not check: {exc.message if stale else f'{type(exc).__name__}: {exc}'}",
                check_id="evidence-freshness",
                warn=True,
                fix=UPDATE_COMMAND if stale else None,
            )
        ]
    if block is None:
        return []
    return [
        _row(block, "coverage", "Coverage evidence", check_id="coverage-evidence"),
        _row(block, "runtime", "Runtime evidence", check_id="runtime-evidence"),
    ]


#: What each catalog state reads as in a plugin row (``plugins.catalog.CatalogRow``).
_PLUGIN_STATE_WORDS = {
    "synced": "connected",
    "not_synced": "set up, no sync stored yet",
    "needs_settings": "needs a setting",
    "not_installed": "not installed",
    "not_loaded": "installed but did not load",
    "not_applicable": "nothing to read in this repository",
}


def _has_reason(row: dict) -> bool:
    """A suggested, installed or connected plugin: one with something to say here."""
    installed = row["package"] is not None and row["state"] != "not_installed"
    return bool(row["signal"]) or installed or row["state"] == "synced"


def _plugin_words(row: dict) -> str:
    """Why the repo suggests it, then its state: ``found X; needs Y``."""
    words = _PLUGIN_STATE_WORDS.get(row["state"], row["state"])
    if row["state"] == "needs_settings" and row["missing"]:
        words = f"needs {', '.join(m['key'] for m in row['missing'])}"
    return f"found {row['signal']['evidence']}; {words}" if row["signal"] else words


def plugin_rows(ctx: CheckContext) -> list[DoctorCheck]:
    """One row per plugin this repository gives a reason for or has set up.

    The catalog rows ``repowise plugins`` lists. A step not taken yet is not
    a fault, so only an installed plugin that did not load warns.
    """
    from repowise.cli.commands.plugins_cmd import _available
    from repowise.cli.ui import repo_environ

    try:
        rows = _available(ctx.repo_path, repo_environ(ctx.repo_path))
    except Exception:  # the plugins command has its own report; doctor goes on
        return []
    out = []
    for row in filter(_has_reason, rows):
        words, fix = _plugin_words(row), row["next_command"]
        out.append(
            _check(
                f"Plugin: {row['title']}",
                True,
                f"{words}; run {fix}" if fix else words,
                check_id=f"plugin-{row['id']}",
                warn=row["state"] == "not_loaded",
                fix=fix,
                data={"state": row["state"], "signal": row["signal"]},
            )
        )
    return out
