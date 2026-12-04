"""Lead a speed question's answer with what stored runs measured.

A question about what is slow, what to make faster or where the hot path is
has a measured answer when runtime evidence is stored: the ranked rows
``get_health(include=["performance"])`` serves under ``performance_measured``.
Retrieval alone never surfaces them, with or without a model, so an agent
doing speed work read best-guess files and never saw the measured function.

Read at request time from ``crud.measured_costs``, the reader every measured
surface shares, so a cached reply still carries the newest run. Nothing is
added when the question is not about speed or no function is ranked: every
other reply stays byte-identical.
"""

from __future__ import annotations

import logging
import re
from typing import Any

_log = logging.getLogger(__name__)

#: Rows an answer leads with. ``get_health`` pages the rest.
MEASURED_ANSWER_ROWS = 3

#: Rows per run read for a scoped question, before the scope cut: the reader's ceiling.
_SCOPED_READ = 10

#: Groups of ``measured_costs`` that name functions, in the order they lead.
#: ``measured_in_tests`` never leads (unit-test runs), as on ``get_health``.
_GROUPS = ("measured", "routes", "statements")

#: Clear speed intent only. Words that also name code or unrelated settings
#: stay out: ``hotspot`` (churn), ``profile`` (user profiles), ``fast``
#: (fast-forward, ``--fast``), ``performance`` alone (the health pillar) and
#: ``optimizer`` (compiler passes). ``\b`` keeps identifiers such as
#: ``slow_query_log`` out, since ``_`` is a word character. A hyphenated
#: ``hot-path`` or ``measured-hot function`` names a concept, not where this
#: code spends its time, so ``hot`` counts only as a separate word.
_SPEED_INTENT = re.compile(
    r"""\b(?:
        slow(?:er|est|ness|ly|s|ing|down|downs)?
      | faster | fastest | quicker
      | speed(?:s|ing)?[\s-]+(?:\w+\s+){0,2}?up | speed-?ups?
      | (?<![-\w])hot\s+(?:path|loop|function|code)s? | hottest
      | bottlenecks?
      | latenc(?:y|ies) | throughput
      | (?:cpu|wall)[\s-]+(?:time|clock|bound|usage|cost)
      | tak(?:es?|ing)\s+(?:so\s+|too\s+|very\s+)?long
      | time\s+(?:is\s+)?spent | spends?\s+(?:\w+\s+){0,4}?time
      | (?:reduce|cut|lower|dominat\w*)\s+(?:the\s+)?(?:runtime|run\s+time)
      | (?:improve|boost|better|poor|bad)\s+(?:the\s+)?performance
      | performance\s+(?:problem|issue|bottleneck|regression|hit|cost)s?
      | optimi[sz](?:e|es|ing)
    )\b""",
    re.IGNORECASE | re.VERBOSE,
)


def wants_measured(question: str) -> bool:
    """Whether *question* asks what is slow, how to make code faster or where time goes."""
    return bool(question) and bool(_SPEED_INTENT.search(question))


async def attach_measured(
    payload: dict[str, Any], repo: str | None, question: str, scope: str | None
) -> None:
    """Lead *payload* with the measured rows when the question is about speed.

    Never raises: the answer stands without them.
    """
    if repo == "all" or payload.get("error") or not wants_measured(question):
        return
    try:
        view, prefixes = await _measured_view(repo, scope)
    except Exception:
        _log.debug("get_answer: measured rows skipped", exc_info=True)
        return
    block = measured_block(view, prefixes)
    if block is None:
        return
    lead = _lead_sentence(block)
    # Rebuilt so the block reads right after the answer, ahead of the evidence rows.
    rebuilt: dict[str, Any] = {}
    for key, value in payload.items():
        if key != "answer":
            rebuilt[key] = value
            continue
        rebuilt[key] = f"{lead} {value}" if isinstance(value, str) and value else lead
        rebuilt["measured"] = block
    rebuilt.setdefault("measured", block)
    payload.clear()
    payload.update(rebuilt)


async def _measured_view(
    repo: str | None, scope: str | None
) -> tuple[dict[str, Any] | None, tuple[str, ...]]:
    """The ranked rows, and the path prefixes *scope* names as ``get_answer`` reads it."""
    from repowise.core.persistence.crud import measured_costs
    from repowise.core.persistence.database import get_session
    from repowise.server.mcp_server._helpers import _get_repo, _resolve_repo_context
    from repowise.server.mcp_server._page_paths import SCOPE_SEPARATOR
    from repowise.server.mcp_server.tool_answer.evidence import _repo_root
    from repowise.server.mcp_server.tool_answer.scope import resolve_scope

    ctx = await _resolve_repo_context(repo)
    async with get_session(ctx.session_factory) as session:
        repo_id = (await _get_repo(session)).id
        # A wide read: the scope cut comes after it, so a scoped question still
        # finds an in-scope row ranked below the first three.
        limit = _SCOPED_READ if scope else MEASURED_ANSWER_ROWS
        view = await measured_costs(session, repo_id, limit=limit)
        if view is None or not scope:
            return view, ()
        canonical = (await resolve_scope(session, repo_id, scope, _repo_root(ctx))).scope
    # A scope the index does not hold leads with nothing, as it searches nothing.
    if not canonical:
        return None, ()
    return view, tuple(canonical.split(SCOPE_SEPARATOR))


def measured_block(
    view: dict[str, Any] | None, prefixes: tuple[str, ...] = ()
) -> dict[str, Any] | None:
    """The ``measured`` block from a ``measured_costs`` *view*: up to
    :data:`MEASURED_ANSWER_ROWS` rows in the reader's order, each run they come
    from once with how to verify a fix. ``None`` when no row is in scope."""
    from repowise.core.evidence.action_row import row_compact
    from repowise.core.ingestion.symbol_identity import file_of_symbol

    if not view:
        return None
    rows: list[dict[str, Any]] = []
    runs: dict[str, dict[str, Any]] = {}
    for group in _GROUPS:
        found = view.get(group) or {}
        by_id = {run["run_id"]: run for run in found.get("runs", [])}
        for row in found.get("rows", []):
            if len(rows) == MEASURED_ANSWER_ROWS:
                break
            path = file_of_symbol(row["symbol_id"])
            if prefixes and not any(path == p or path.startswith(f"{p}/") for p in prefixes):
                continue
            run = by_id.get(row["run_id"], {})
            compact = row_compact(row)
            del compact["run_id"]
            if isinstance(compact.get("share"), float):
                compact["share"] = round(compact["share"], 3)
            compact["workload"] = run.get("workload_name")
            rows.append(compact)
            if run and run["run_id"] not in runs:
                runs[run["run_id"]] = _run(run)
    if not rows:
        return None
    if len(runs) == 1:
        # One run: it names the workload once.
        for row in rows:
            del row["workload"]
    return {
        "rows": rows,
        "runs": list(runs.values()),
        "more": 'get_health(include=["performance"])',
    }


def _run(run: dict[str, Any]) -> dict[str, Any]:
    """The run a row came from: its workload, age, how to check a fix and,
    when repo code barely explains its time, the run's note saying so."""
    from repowise.core.evidence.action_row import run_verify

    out = {"workload": run.get("workload_name"), "age_days": run.get("age_days")}
    verify = run_verify(run)
    if verify:
        out["verify"] = verify
    for key in ("note", "changed_since"):
        if run.get(key):
            out[key] = run[key]
    return out


def _lead_sentence(block: dict[str, Any]) -> str:
    """``Measured by stored runtime evidence: `fn` 60%, `g` 12% of `workload` ...``."""
    named = {run["workload"] for run in block["runs"]}
    parts = []
    for row in block["rows"]:
        share = row.get("share")
        cost = f" {share:.0%}" if isinstance(share, int | float) else ""
        # With one run the workload follows the last row instead of each one.
        where = f" of `{row['workload']}`" if row.get("workload") else ""
        parts.append(f"`{row['symbol_id']}`{cost}{where}")
    tail = f" of `{next(iter(named))}`" if len(named) == 1 and None not in named else ""
    return f"Measured by stored runtime evidence: {', '.join(parts)}{tail} (rows in `measured`)."


__all__ = ["MEASURED_ANSWER_ROWS", "attach_measured", "measured_block", "wants_measured"]
