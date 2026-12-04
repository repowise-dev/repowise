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
from collections.abc import Iterator
from typing import Any

from repowise.core.evidence.payloads import LEAD_ROW_GROUPS

_log = logging.getLogger(__name__)

#: Rows an answer leads with. ``get_health`` pages the rest.
MEASURED_ANSWER_ROWS = 3

#: Rows per run read before the scope cut and the question's own names pick
#: three. The reader ranks ten per run by default (``evidence.rank_top_n``); a
#: row ranked below what it read is not seen here, and ``more`` reaches it.
_READ_PER_RUN = 10

#: Words of a question that may name a function or file.
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

#: ``grounding`` of replies that answer a different kind of question.
_OWN_ANSWER = frozenset({"git_history", "data_shape"})

#: ``measured_in_tests`` never leads (unit-test runs), as on ``get_health``.
_GROUPS = LEAD_ROW_GROUPS

#: Clear speed intent only. Words that also name code or unrelated settings
#: stay out: ``hotspot`` (churn), ``profile`` (user profiles), ``fast``
#: (fast-forward, ``--fast``), ``performance`` alone (the health pillar) and
#: ``optimizer`` (compiler passes). ``\b`` keeps identifiers such as
#: ``slow_query_log`` out, since ``_`` is a word character. A hyphenated
#: ``hot-path`` or ``measured-hot function`` names a concept, not where this
#: code spends its time, so ``hot`` counts only as a separate word; a
#: hyphenated name (``faster-whisper``, ``slow-start``) is not a speed word.
#: ``slow query log`` is a setting, and ``latency`` or ``throughput`` naming a
#: metric, a config or a chart is not a question about this code's speed.
_SPEED_INTENT = re.compile(
    r"""\b(?:
        (?<![-\w])slow(?:er|est|ness|ly|s|ing|down|downs)?(?!-|\s+(?:query\s+)?logs?\b)
      | (?<![-\w])(?:faster|fastest|quicker)(?!-)
      | speed(?:s|ing)?[\s-]+(?:\w+\s+){0,2}?up | speed-?ups?
      | (?<![-\w])hot\s+(?:path|loop|function|code)s? | hottest
      | bottlenecks?
      | (?:latenc(?:y|ies)|throughput)(?!\s+(?:metric|histogram|percentile|counter|gauge|
          config|setting|field|header|log|budget|slo|sla|test|chart|graph|dashboard)s?\b)
      | where\s+(?:does|did|do)\s+(?:the|its|their|all\s+the)\s+time\s+go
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
    # An origin or data-shape reply answers what was asked from git or source.
    if payload.get("grounding") in _OWN_ANSWER:
        return
    try:
        view, prefixes = await _measured_view(repo, scope)
    except Exception:
        _log.debug("get_answer: measured rows skipped", exc_info=True)
        return
    block = measured_block(view, prefixes, question)
    if block is None:
        return
    _lead_with(payload, block)


def _lead_with(payload: dict[str, Any], block: dict[str, Any]) -> None:
    """Open ``answer`` with the rows and place the block right after it."""
    lead = _lead_sentence(block)
    rebuilt: dict[str, Any] = {}
    for key, value in payload.items():
        rebuilt[key] = value
        if key != "answer":
            continue
        if isinstance(value, str):
            rebuilt[key] = f"{lead} {value}" if value else lead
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
        view = await measured_costs(session, repo_id, limit=_READ_PER_RUN)
        if view is None or not scope:
            return view, ()
        scoped = await resolve_scope(session, repo_id, scope, _repo_root(ctx))
    if scoped.scope:
        return view, tuple(scoped.scope.split(SCOPE_SEPARATOR))
    # "." or "," is unscoped, as get_answer reads it; a scope the index does
    # not hold leads with nothing, as it searches nothing.
    return (None if scoped.missing else view), ()


def measured_block(
    view: dict[str, Any] | None, prefixes: tuple[str, ...] = (), question: str = ""
) -> dict[str, Any] | None:
    """The ``measured`` block from a ``measured_costs`` *view*: up to
    :data:`MEASURED_ANSWER_ROWS` rows, each run they come from once with how
    to verify a fix. ``None`` when no row is in scope.

    A function or file *question* names is never cut from the rows. They are
    listed by share, largest first (ties in the reader's order), after a
    function the question names: a file stem is often a plain word ("CLI",
    "Z-machine"), so it keeps its row in but never moves the measured order."""
    words = {w.lower() for w in _NAME.findall(question)}
    candidates = list(_rows_in_scope(view or {}, prefixes))
    # Stable: the reader's order holds within each half.
    candidates.sort(key=lambda pair: not _named_by(pair[0]["symbol_id"], words))
    picked = candidates[:MEASURED_ANSWER_ROWS]
    if not picked:
        return None
    picked.sort(key=lambda pair: _listed_order(pair[0], words))
    runs = {run["run_id"]: _run(run) for _, run in picked if run}
    # One run is named once, on the run; several keep each row's run id.
    several = len(runs) > 1
    if several:
        for run_id, run in runs.items():
            run["run_id"] = run_id
    return {
        "rows": [_row(row, keep_run=several) for row, _ in picked],
        "runs": list(runs.values()),
        "more": 'get_health(include=["performance"])',
    }


def _named_by(symbol_id: str, words: set[str]) -> bool:
    """Whether *words* name the function (its last name part) or its file (the stem)."""
    stem = symbol_id.partition("::")[0].rsplit("/", 1)[-1].split(".", 1)[0].lower()
    return _names_function(symbol_id, words) or (bool(stem) and stem in words)


def _names_function(symbol_id: str, words: set[str]) -> bool:
    """Whether *words* name the function itself (its last name part)."""
    qualified = symbol_id.partition("::")[2]
    leaf = re.split(r"[.:]+", qualified)[-1].lower() if qualified else ""
    return leaf not in ("", "<module>") and leaf in words


def _listed_order(row: dict[str, Any], words: set[str]) -> tuple[bool, float]:
    """A named function first, then the largest share; a row with no share
    (a traced run ranks by order alone) after the rows that have one."""
    share = row.get("share")
    cost = -share if isinstance(share, int | float) else float("inf")
    return not _names_function(row["symbol_id"], words), cost


def _rows_in_scope(
    view: dict[str, Any], prefixes: tuple[str, ...]
) -> Iterator[tuple[dict[str, Any], dict[str, Any]]]:
    """Each ranked row under *prefixes* with the run it came from, group by group."""
    from repowise.core.ingestion.symbol_identity import file_of_symbol

    for group in _GROUPS:
        found = view.get(group) or {}
        by_id = {run["run_id"]: run for run in found.get("runs", [])}
        for row in found.get("rows", []):
            path = file_of_symbol(row["symbol_id"])
            if not prefixes or any(path == p or path.startswith(f"{p}/") for p in prefixes):
                yield row, by_id.get(row["run_id"], {})


def _row(row: dict[str, Any], *, keep_run: bool) -> dict[str, Any]:
    """The row's ``get_health`` form; its ``run_id`` only beside other runs' rows."""
    from repowise.core.evidence.action_row import row_compact

    out = row_compact(row)
    if not keep_run:
        del out["run_id"]
    if isinstance(out.get("share"), float):
        out["share"] = round(out["share"], 3)
    return out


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
    runs = block["runs"]
    workload = {run.get("run_id"): run["workload"] for run in runs}
    parts = []
    for row in block["rows"]:
        share = row.get("share")
        cost = f" {share:.0%}" if isinstance(share, int | float) else ""
        # Beside other runs each row names its own workload; one run is named last.
        name = workload.get(row["run_id"]) if "run_id" in row else None
        where = f" of `{name}`" if name else ""
        parts.append(f"`{row['symbol_id']}`{cost}{where}")
    one = runs[0]["workload"] if len(runs) == 1 else None
    tail = f" of `{one}`" if one else ""
    return f"Measured by stored runtime evidence: {', '.join(parts)}{tail} (rows in `measured`)."


__all__ = ["MEASURED_ANSWER_ROWS", "attach_measured", "measured_block", "wants_measured"]
