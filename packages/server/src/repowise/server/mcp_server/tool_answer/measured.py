"""Lead a speed question's answer with what stored runs measured.

A question about what is slow, what to make faster or where the hot path is
has a measured answer when runtime evidence is stored: the ranked rows
``get_health(include=["performance"])`` serves under ``performance_measured``.
Retrieval alone never surfaces them, with or without a model, so an agent
doing speed work read best-guess files and never saw the measured function.

Read at request time from ``crud.measured_costs``, the reader every measured
surface shares, so a cached reply still carries the newest run. Nothing is
added when the question is not about speed: every other reply stays
byte-identical. A speed question with nothing a speed answer may lead with
gets a small ``measured`` block instead, ``status`` saying why and
``command`` what fixes it (``get_health``'s empty-state tokens), so the
agent learns it can profile a run. When the newest stored run ranks nothing
for a reason it knows (its time is outside repo code, or it was too short),
``note`` says so and the answer opens with it: that is the measured answer.
A question that names a stored workload (its command, or a file it runs) is
answered from that workload's runs alone, ``unit_test`` runs included.
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Collection, Iterator, Mapping
from typing import Any

from repowise.core.evidence.payloads import LEAD_ROW_GROUPS
from repowise.server.mcp_server.tool_answer.verify import Anchor, verify_line

_log = logging.getLogger(__name__)

#: Rows an answer leads with. ``get_health`` pages the rest.
MEASURED_ANSWER_ROWS = 3

#: Where the rest of the rows are: ``measured.more``.
_MORE = 'get_health(include=["performance"])'

#: Rows per run read before the scope cut and the question's own names pick
#: three. The reader ranks ten per run by default (``evidence.rank_top_n``); a
#: row ranked below what it read is not seen here, and ``more`` reaches it.
_READ_PER_RUN = 10

#: Leading characters of a run id shown beside another run's rows: the stored
#: id is 32 hex, and a reply holds at most three runs. Ids of one reply that
#: share these show more (:func:`_short_run_ids`), so no short id names two runs.
_RUN_ID_CHARS = 8

#: Words of a question that may name a function or file.
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

#: ``grounding`` of replies that answer a different kind of question.
_OWN_ANSWER = frozenset({"git_history", "data_shape"})

#: ``measured_in_tests`` never leads (unit-test runs), as on ``get_health``.
_GROUPS = LEAD_ROW_GROUPS

#: The profile runs' groups a question naming a workload reads, unit-test runs
#: included: workloads are named from profile runs, never from production windows.
_PROFILE_GROUPS = ("measured", "measured_in_tests")

#: A file name (``test_x.py``), as a question writes a test file on its own.
_FILE = re.compile(r"[\w-]+(?:\.[\w-]+)*\.[A-Za-z]\w*")

#: A plain word (``python``, ``status``, ``main``) also names a tool or a
#: concept, so as a workload's whole name or command it names nothing.
_PLAIN_WORD = re.compile(r"[A-Za-z]+")

#: The step a reply writes when it rests on a file retrieval guessed
#: (:func:`.verify.verify_line` below high confidence, no body served).
_GUESSED_VERIFY = re.compile(r"Verify by reading [^;]*; if that falls short, search_codebase\.")

#: An HTTP verb written before a path (``GET /api/v1/products``) names a route.
_ROUTE_ASKED = re.compile(r"\b(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\s+(/[^\s?#,;'\"`)]*)")

#: Clear speed intent only. Words that also name code or unrelated settings
#: stay out: ``hotspot`` (churn), ``fast``
#: (fast-forward, ``--fast``), ``performance`` alone (the health pillar) and
#: ``optimizer`` (compiler passes). ``\b`` keeps identifiers such as
#: ``slow_query_log`` out, since ``_`` is a word character. A hyphenated
#: ``hot-path`` or ``measured-hot function`` names a concept, not where this
#: code spends its time, so ``hot`` counts only as a separate word; a
#: hyphenated name (``faster-whisper``, ``slow-start``) is not a speed word.
#: ``slow query log`` is a setting, and ``latency`` or ``throughput`` naming a
#: metric, a config or a chart is not a question about this code's speed.
#: ``profile`` also names user, config and tool profiles, and ``profiling``
#: the profiler's own wiring (``enable profiling``, ``profiling middleware``),
#: so each counts only where it profiles code: the verb with its object (``how
#: do I profile the indexer``, ``when profiling the export``, ``code paths
#: for profiling.``), ``the profiled run``, or a profiler's output (``CPU profile``).
#: ``expensive`` and ``costly`` also price things (an LLM call, a cloud bill),
#: so each counts only of statements, queries, loops or functions: ``expensive
#: queries``, ``statements are expensive``, ``queries take the most time``
#: (``query parameters`` or a ``search query`` alone is not a speed word).
_WORK = r"(?:statements?|quer(?:y|ies)|sql|loops?|functions?)"
#: What else ``expensive`` prices: work on the code, not its run.
_NOT_RUN_COST = r"(?!\s+to\s+(?:maintain|build|write|change|test|read|review|own|fix|port)\b)"
#: A person ``profile``/``profiling`` names: next, or after one modifier when
#: it ends the clause (``the logged-in user``; ``the admin user page`` is code).
#: Only the nouns that never name code take a modifier: ``the http client``
#: and ``the billing account`` are code to profile.
_PERSON = r"(?:user|customer|account|member|visitor|client|audience)s?\b"
_NOT_PERSON = rf"(?!\s+{_PERSON}|\s+[\w-]+\s+(?:user|customer|visitor)s?\b\s*(?:[.?!,;:]|$))"
#: A setting ``for profiling`` names (``the flag for profiling?``), not profiling code.
_NOT_SETTING = "".join(
    rf"(?<!{w}\s)"
    for w in ("flag", "flags", "option", "options", "setting", "settings", "switch", "switches")
)
#: Code that handles a profile's file (``wall-clock profile parser``), not a profile of code.
_TOOLING = r"(?:parser|format|reader|writer|loader|schema|type)s?\b"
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
      | (?:cpu|wall)[\s-]+(?:time|clock|bound|usage|cost)(?!\s+profiles?\s+_TOOLING)
      | tak(?:es?|ing)\s+(?:so\s+|too\s+|very\s+)?long
      | time\s+(?:is\s+)?spent | spends?\s+(?:\w+\s+){0,4}?time
      | (?:reduce|cut|lower|dominat\w*)\s+(?:the\s+)?(?:runtime|run\s+time)
      | (?:improve|boost|better|poor|bad)\s+(?:the\s+)?performance
      | performance\s+(?:problem|issue|bottleneck|regression|hit|cost)s?
      | optimi[sz](?:e|es|ing)
      | (?:when|while|after|before|_NOT_SETTING\bfor)\s+profiling(?=\s*(?:[.?!,;:]|$))
      | (?<![-\w])(?<!user\s)(?<!data\s)profiling\s+(?:the|it|this|that|my|our|its)\b_NOT_PERSON
      | (?:the|a|this|that|my|our|its)\s+profiled\s+(?:run|workload|command|build|request|job)s?
      | (?:cpu|wall[\s-]clock|py-?spy|flame\s?graph|speedscope)\s+profiles?(?!\s+_TOOLING)
      | (?:i|we|you|should|could|would|let's|help\s+me)\s+profile\s+(?:the|it|this|that|my|our|its)\b
          _NOT_PERSON
      | (?<!least\s)(?:expensive|costly|costliest|heaviest)\s+(?:\w+\s+)?_WORK
      | _WORK\s+(?:are|is|were|was)\s+(?:the\s+|so\s+|too\s+)?(?:most\s+|more\s+)?
          (?:expensive|costly)_NOT_RUN_COST
      | (?:statements?|quer(?:y|ies)|sql)\s+(?:\w+\s+)?(?:takes?|took|spends?|eats?|uses?|used)
          \s+(?:the\s+)?most\s+(?:time|cpu|wall)
      | (?:statements?|quer(?:y|ies)|sql)\s+(?:\w+\s+)?(?:takes?|took)\s+(?:the\s+)?longest
    )\b""".replace("_WORK", _WORK)
    .replace("_NOT_RUN_COST", _NOT_RUN_COST)
    .replace("_NOT_PERSON", _NOT_PERSON)
    .replace("_NOT_SETTING", _NOT_SETTING)
    .replace("_TOOLING", _TOOLING),
    re.IGNORECASE | re.VERBOSE,
)


def wants_measured(question: str) -> bool:
    """Whether *question* asks what is slow, how to make code faster or where time goes."""
    return bool(question) and bool(_SPEED_INTENT.search(question))


def route_verbs(question: str) -> set[str]:
    """The HTTP verbs a speed *question* writes before a route's path.

    ``GET`` in "why is GET /api/v1/products slow" names the route's method, not
    a symbol: read as one, the reply became every ``GET`` definition in the
    repo. The measured route row is what answers it. Any other question keeps
    its identifiers (a Next.js handler is a function named ``GET``).
    """
    if not wants_measured(question):
        return set()
    asked = {verb for verb, _ in _ROUTE_ASKED.findall(question)}
    # A verb also written on its own ("the GET handler") stays an identifier.
    return {
        v
        for v in asked
        if len(re.findall(rf"\b{v}\b", question))
        == sum(1 for verb, _ in _ROUTE_ASKED.findall(question) if verb == v)
    }


def _asked_routes(question: str) -> set[str]:
    """``METHOD template`` of each route *question* writes, in the join's form."""
    return {_route_key(f"{m} {p.rstrip('.')}") for m, p in _ROUTE_ASKED.findall(question)}


def _route_key(label: str) -> str:
    from repowise.core.evidence.route_join import route_template

    method, _, path = label.partition(" ")
    return f"{method.upper()} {route_template(path)}"


def _asked_workloads(
    question: str, workloads: Mapping[str, Collection[str]]
) -> dict[str, Collection[str]]:
    """The stored workloads *question* names, from ``{name: commands}``, with their commands.

    By its whole name or command (``hermes status``, ``pytest -q tests/x.py``),
    or as an installed program runs it (``openclaw config get`` for ``node
    openclaw.mjs config get``: :func:`_as_program`); a plain word (``python``, ``main``) names nothing, and a name inside a
    longer one the question names (``hermes`` in ``hermes --version``) is not
    named. Failing that, by a test file or directory its name or command runs
    (``tests/agent/test_x.py``, or ``test_x.py`` alone): a script that is not a
    test (``manage.py``) runs under several commands, so its file alone names
    none of them. Ceiling: a workload named only by a plain word is not
    matched; it needs a ``--workload`` name that is not one.
    """
    whole = {
        name
        for name, commands in workloads.items()
        if any(
            _mentions(question, k)
            for k in _as_program((name, *commands))
            if not _PLAIN_WORD.fullmatch(k)
        )
    }
    if whole:
        return {
            n: workloads[n] for n in whole if not any(n != m and _mentions(m, n) for m in whole)
        }
    return {
        name: commands
        for name, commands in workloads.items()
        if any(_mentions(question, k) for k in _test_paths((name, *commands)))
    }


def _as_program(commands: Collection[str]) -> set[str]:
    """*commands*, and each one that runs a script with arguments (``node
    openclaw.mjs config get``) as the script's installed name runs it
    (``openclaw config get``)."""
    out = set(commands)
    for command in commands:
        tokens = command.split()
        script = tokens[1].rsplit("/", 1)[-1] if len(tokens) > 2 else ""
        if _FILE.fullmatch(script):
            out.add(" ".join([script.split(".", 1)[0], *tokens[2:]]))
    return out


def _test_paths(commands: Collection[str]) -> set[str]:
    """Each test file or directory *commands* run (``code_origin``), as a path
    and, for a file, its name alone."""
    from repowise.core.code_origin import path_origin

    keys: set[str] = set()
    for token in (t for c in commands for t in c.split()):
        token = token.removeprefix("./").rstrip("/")
        if token.startswith("-") or not token or path_origin(token) != "test":
            continue
        base = token.rsplit("/", 1)[-1]
        if "/" in token:
            keys.add(token)
        if _FILE.fullmatch(base):
            keys.add(base)
    return keys


def _mentions(text: str, key: str) -> bool:
    """Whether *text* writes *key* whole, any case: not inside a longer name,
    path or file name (``cli`` in ``cli.js``); a sentence's full stop may follow."""
    return bool(_mention(key).search(text))


def _mention(key: str) -> re.Pattern[str]:
    return re.compile(rf"(?<![\w./-]){re.escape(key)}(?![\w/-]|\.\w)", re.IGNORECASE)


def _without_workloads(question: str, workloads: Mapping[str, Collection[str]]) -> str:
    """*question* with each mention of a named workload cut out (its name or
    command, as its program runs it, or a test path it runs): those words name
    the workload, not a function or file of it (``openclaw`` of ``openclaw
    config get`` is not ``openclaw.mjs``). A name written apart stays
    (``get`` in "why is get slow in claw config get")."""
    for name, commands in workloads.items():
        keys = _as_program((name, *commands)) | _test_paths((name, *commands))
        for key in sorted(keys, key=len, reverse=True):
            question = _mention(key).sub(" ", question)
    return question


def _names_route(row: dict[str, Any], asked: set[str]) -> bool:
    """Whether *row* is a route row for a route the question writes."""
    facts = row.get("routes") or {}
    return bool(asked) and any(_route_key(r) in asked for r in facts.get("routes") or ())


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
        view, prefixes, hint, in_scope, driven, workloads, unjoined = await _measured_view(
            repo, scope, question
        )
    except Exception:
        _log.debug("get_answer: measured rows skipped", exc_info=True)
        return
    picked = _picked_rows(view, prefixes, question, driven, workloads)
    block = _block(picked, tests_lead=bool(workloads)) if picked else None
    if block is not None:
        _short_run_ids(block, _listed_run_ids(view))
        if unjoined:
            block = {"asked_route": f"{unjoined}, so the rows are the scope's", **block}
        _lead_with(payload, block, await _explained_clause(picked, view, question, block, repo))
    elif hint is not None:
        # No row leads at all: why, and what changes it, says more than the route.
        _place_hint(payload, hint, lead=in_scope)
    elif unjoined and in_scope:
        # No row is the asked route's: the run's other rows are not its, so
        # none stands in for it and the clause is the measured answer.
        clause = f"{unjoined}, so no measured row is known to be under it"
        _lead_answer(payload, f"{clause}.")
        _place_after_answer(payload, {"asked_route": clause, "more": _MORE})


def _lead_with(
    payload: dict[str, Any], block: dict[str, Any], explained: str | None = None
) -> None:
    """Open ``answer`` with the rows and place the block right after it; a
    route the question asks that no row is for says so first (``asked_route``),
    and how much of an asked route's time the rows explain follows them
    (*explained*, :func:`_explained_clause`)."""
    lead = _lead_sentence(block)
    if block.get("asked_route"):
        lead = f"{block['asked_route']}. {lead}"
    if explained:
        lead = f"{lead} {explained}"
    _lead_answer(payload, lead)
    _verify_the_lead(payload, block["rows"][0]["symbol_id"])
    _place_after_answer(payload, block)


def _verify_the_lead(payload: dict[str, Any], symbol_id: str) -> None:
    """Point a step that would read a guessed file at the top measured row.

    The rows answer the question; a verify step resting on retrieval's weak
    guess (a script whose name shares a word with the question) sends the
    agent away from them, and so does a step on another function of the
    row's file (``api`` beside the row's ``api_projects``). A step already on
    the row's function stays.
    """
    path, _, name = symbol_id.partition("::")
    shown = name.replace("::", ".") or None
    step = verify_line(Anchor(path, shown), "low")

    on_path = re.compile(rf"(?<![\w./-]){re.escape(path)}(?![\w/-])")

    # The function by its last name, overload suffix off (``Cache::Read#1(Int32)``
    # reads as ``Read``); a module's import-time row is the file itself.
    leaf = re.split(r"[.:]+", name.split("#", 1)[0])[-1] if name else ""
    on_name = (
        re.compile(rf"`(?:[\w.]+\.)?{re.escape(leaf)}`") if leaf and leaf != "<module>" else None
    )

    def swap(match: re.Match[str]) -> str:
        text = match.group()
        on_row = on_path.search(text) and (on_name is None or on_name.search(text))
        return text if on_row else step

    for key in ("answer", "next_action_hint"):
        text = payload.get(key)
        if isinstance(text, str):
            payload[key] = _GUESSED_VERIFY.sub(swap, text)


def _place_hint(payload: dict[str, Any], hint: dict[str, Any], *, lead: bool) -> None:
    """Put *hint* under ``measured``; with a ``note``, open ``answer`` with its
    first sentence: a stored run that ranks nothing still answers the question
    (its time is outside repo code, or it was too short). ``note`` keeps the
    rest (where the time is and what moves it). Without *lead* (a scope the
    index does not hold, which answers nothing) ``answer`` is left as it was."""
    note = hint.get("note")
    if note and lead:
        first = note.split(". ", 1)[0].rstrip(".")
        _lead_answer(payload, f"Stored runtime evidence for {first}.")
    _place_after_answer(payload, hint)


def _lead_answer(payload: dict[str, Any], lead: str) -> None:
    """Open ``answer`` with *lead*, when the reply has one."""
    answer = payload.get("answer")
    if isinstance(answer, str):
        payload["answer"] = f"{lead} {answer}" if answer else lead


def _place_after_answer(payload: dict[str, Any], block: dict[str, Any]) -> None:
    """Put *block* under ``measured``, right after ``answer`` (last without one)."""
    rebuilt: dict[str, Any] = {}
    for key, value in payload.items():
        rebuilt[key] = value
        if key == "answer":
            rebuilt["measured"] = block
    rebuilt.setdefault("measured", block)
    payload.clear()
    payload.update(rebuilt)


async def _no_lead_hint(session: Any, repo_id: str) -> dict[str, Any] | None:
    """Why a speed answer has no measured rows to lead with, and the command that
    changes it; None when no token says so.

    With no run of a leading class stored (an entry point, a load test or
    production), ``no_runtime_data`` when nothing is stored and
    ``no_program_run`` when only test or benchmark runs are, both pointing at
    evidence setup. Otherwise ``unranked_reason``'s token (``stale``,
    ``needs_update``, ``not_ranked``, ...), as ``get_health(include=["performance"])``
    reports it; ``command`` only when one changes it, and for ``not_ranked``
    ``note``, why the newest run of a leading class ranks nothing, when one
    is known (the answer then opens with it).
    """
    from repowise.core.evidence.setup import SETUP_COMMAND
    from repowise.core.persistence.crud import (
        newest_evidence_run,
        newest_unranked_note,
        stores_lead_run,
        unranked_command,
        unranked_reason,
    )

    if not await stores_lead_run(session, repo_id):
        runs, _newest = await newest_evidence_run(session, repo_id)
        return {"status": "no_program_run" if runs else "no_runtime_data", "command": SETUP_COMMAND}
    status = await unranked_reason(session, repo_id)
    if status == "measured":
        return None
    command = unranked_command(status)
    hint: dict[str, Any] = {"status": status, **({"command": command} if command else {})}
    if status == "not_ranked":
        note = await newest_unranked_note(session, repo_id, lead_only=True)
        if note:
            hint["note"] = note
    return hint


async def _measured_view(
    repo: str | None, scope: str | None, question: str = ""
) -> tuple[
    dict[str, Any] | None,
    tuple[str, ...],
    dict[str, Any] | None,
    bool,
    set[tuple[str, str]],
    dict[str, Collection[str]],
    str | None,
]:
    """The ranked rows, the path prefixes *scope* names as ``get_answer`` reads
    it, when the repository has no row a speed answer may lead with
    (whatever the scope) why (:func:`_no_lead_hint`), whether the index
    holds the scope (one it does not hold answers nothing), the profile
    rows a route *question* writes drives (:func:`_driven_rows`), the
    stored workloads it names (:func:`_asked_workloads`; none beside a
    route, which names its own rows) and why no row is for a route it
    writes (:func:`_unjoined_routes`). With workloads named, the hint is why
    they rank nothing (:func:`_workload_hint`) and no other workload's."""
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
        workloads, hint = await _asked_and_hint(session, repo_id, view, question)
        driven = await _driven_rows(session, view, question)
        unjoined = await _unjoined_routes(session, repo_id, view, question)
        # A hint's note leads the answer too, so its scope is read as for rows.
        if not scope or (view is None and not (hint or {}).get("note")):
            return view, (), hint, True, driven, workloads, unjoined
        scoped = await resolve_scope(session, repo_id, scope, _repo_root(ctx))
    if scoped.scope:
        prefixes = tuple(scoped.scope.split(SCOPE_SEPARATOR))
        return view, prefixes, hint, True, driven, workloads, unjoined
    # "." or "," is unscoped, as get_answer reads it; a scope the index does
    # not hold leads with nothing, as it searches nothing.
    view = None if scoped.missing else view
    return view, (), hint, not scoped.missing, driven, workloads, unjoined


#: Why a route the question writes is on no row, by ``crud.route_join_status``.
_UNJOINED_WHY = {
    "unknown_route": "joined no handler (no route the index read matches it)",
    "ambiguous_route": "joined no handler (several handlers serve it)",
    "no_handler": "joined no handler (its handler is inline, with no function to name)",
    "not_joined": "joined no handler when its window was stored",
    "not_stored": "is in no stored route window",
    "ranked_below": "joined a handler whose row is not among the rows read",
}


async def _unjoined_routes(
    session: Any, repo_id: str, view: dict[str, Any] | None, question: str
) -> str | None:
    """One clause saying why no ranked row is for the routes the question
    writes, when none is for any of them: each joined no handler, and why, or
    its handler's row is not among the rows read. None otherwise, with no read."""
    asked = _asked_routes(question)
    if (
        not asked
        or not view
        or any(_names_route(row, asked) for row, _ in _rows_in_scope(view, ()))
    ):
        return None
    from repowise.core.persistence.crud import route_join_status

    # A route the join status leaves out joined a handler in its window.
    status = {
        **dict.fromkeys(asked, "ranked_below"),
        **await route_join_status(session, repo_id, asked),
    }
    # Two routes at most: the clause says why no row is the route's, no more.
    parts = [f"`{route}` {_UNJOINED_WHY[why]}" for route, why in sorted(status.items())[:2]]
    more = f" (and {len(status) - 2} more routes)" if len(status) > 2 else ""
    return f"{'; '.join(parts)}{more}"


async def _asked_and_hint(
    session: Any, repo_id: str, view: dict[str, Any] | None, question: str
) -> tuple[dict[str, Collection[str]], dict[str, Any] | None]:
    """The stored workloads *question* names (none beside a route) and the hint
    when nothing in *view* answers it: why the named workloads rank nothing, or
    without a named workload why the repository has no row to lead with."""
    from repowise.core.evidence.payloads import view_leads
    from repowise.core.persistence.crud import profile_workloads

    if _asked_routes(question):
        workloads: dict[str, Collection[str]] = {}
    else:
        workloads = _asked_workloads(question, await profile_workloads(session, repo_id))
    if not workloads:
        return workloads, None if view_leads(view) else await _no_lead_hint(session, repo_id)
    if _workload_rows(view, workloads):
        return workloads, None
    return workloads, await _workload_hint(session, repo_id, workloads)


def _workload_rows(view: dict[str, Any] | None, workloads: Collection[str]) -> bool:
    """Whether *view* holds a row of one of *workloads*' runs, ``unit_test`` runs included."""
    return any(
        run.get("workload_name") in workloads
        for _, run in _rows_in_scope(view or {}, (), _PROFILE_GROUPS)
    )


async def _workload_hint(
    session: Any, repo_id: str, workloads: Collection[str]
) -> dict[str, Any] | None:
    """Why the named *workloads* rank nothing, when their newest run says so
    (``crud.newest_unranked_note``); ``None`` otherwise, so another workload's
    rows never answer for them."""
    from repowise.core.persistence.crud import newest_unranked_note

    note = await newest_unranked_note(session, repo_id, workloads=workloads)
    return {"status": "not_ranked", "note": note} if note else None


async def _driven_rows(
    session: Any, view: dict[str, Any] | None, question: str
) -> set[tuple[str, str]]:
    """``(run id, symbol id)`` of each row the handler of a route the
    *question* writes drives: its profile rows (``crud.rows_driven_by``),
    where that route's time goes, which its own row does not say; then the
    production statement rows its requests send (:func:`_statement_rows`).
    Empty, with no read, when the question writes no route or no stored
    route row serves it."""
    asked = _asked_routes(question)
    if not asked or not view:
        return set()
    from repowise.core.persistence.crud import rows_driven_by

    rows = [row for row, _ in _rows_in_scope(view, ())]
    handlers = {row["symbol_id"] for row in rows if _names_route(row, asked)}
    # The handler's own profile row is the route again, not where its time goes.
    profile = [
        (row["run_id"], row["symbol_id"])
        for row in rows
        if not row.get("routes") and not row.get("statements") and row["symbol_id"] not in handlers
    ]
    if not handlers:
        return set()
    # A function that sends statements counts in every profile run its handler drives.
    issuers = {row["symbol_id"] for row in rows if _issues(row)} - handlers
    runs = {run_id for run_id, _ in profile}
    pairs = [*profile, *((r, s) for r in runs for s in issuers)]
    try:
        driven = await rows_driven_by(session, pairs, handlers) if pairs else set()
    except Exception:
        # The route's row still leads; only the order under it is lost.
        _log.debug("get_answer: rows under the asked route skipped", exc_info=True)
        return set()
    # A handler that also serves a route the question does not write may send
    # its statements for that one: they sit under it only when it serves no
    # other, in the one route window, beside one statement window (which
    # window the route's requests reached is otherwise not known).
    alone = (
        _one_window(view, "routes")
        and _one_window(view, "statements")
        and all(
            _route_key(r) in asked
            for row in rows
            if row["symbol_id"] in handlers
            for r in (row.get("routes") or {}).get("routes") or ()
        )
    )
    return driven | (_statement_rows(rows, handlers, driven) if alone else set())


def _one_window(view: dict[str, Any], group: str) -> bool:
    """Whether *view* lists exactly one run in *group*."""
    return len((view.get(group) or {}).get("runs") or ()) == 1


def _issues(row: dict[str, Any]) -> bool:
    """Whether *row* is a function's production statements (not a relationship's)."""
    return bool(row.get("statements")) and not row.get("relationship")


def _statement_rows(
    rows: list[dict[str, Any]], handlers: set[str], driven: set[tuple[str, str]]
) -> set[tuple[str, str]]:
    """The statement rows a route's requests send: a function's when the
    handler is that function or drives it (*driven*, in any profile run), a
    relationship's when a template line the handler drives reads through to
    its lazy load (that line's verdict names the relationship)."""
    sent = {s for _, s in driven} | handlers
    loads = {
        row["verdict"]["symbol"]
        for row in rows
        if (row["run_id"], row["symbol_id"]) in driven and (row.get("verdict") or {}).get("symbol")
    }
    return {
        (row["run_id"], row["symbol_id"])
        for row in rows
        if (
            (_issues(row) and row["symbol_id"] in sent)
            or (row.get("relationship") and row["symbol_id"] in loads)
        )
    }


def measured_block(
    view: dict[str, Any] | None,
    prefixes: tuple[str, ...] = (),
    question: str = "",
    driven: Collection[tuple[str, str]] = (),
    workloads: Mapping[str, Collection[str]] | None = None,
) -> dict[str, Any] | None:
    """The ``measured`` block from a ``measured_costs`` *view*: up to
    :data:`MEASURED_ANSWER_ROWS` rows, each run they come from once with how
    to verify a fix. ``None`` when no row is in scope.

    With *workloads* (the stored workloads the question names, ``{name:
    commands}``) only their runs' rows count, ``unit_test`` runs included: the question is about that
    workload, so another workload's row never leads it.

    A route the question writes leads, then the profile rows that route's
    handler drives (*driven*, ``(run id, symbol id)``: where its time goes,
    which other routes' rows do not say), and no other row but a function the
    question names: the run's other rows are not the route's. With no row for
    the route, unscoped, there is no block (``asked_route`` says why); a scope
    that leaves its handler out keeps the scope's rows. Otherwise a function or file the
    question names is never cut from the rows. They are listed in the
    reader's order (within a run, by share, largest first) after a function
    the question names: a file stem is often a plain word ("CLI",
    "Z-machine"), so it keeps its row in but never moves the measured order.
    Shares of different runs or groups have different wholes, so rows are
    never sorted by share across them."""
    picked = _picked_rows(view, prefixes, question, driven, workloads)
    return _block(picked, tests_lead=bool(workloads)) if picked else None


def _picked_rows(
    view: dict[str, Any] | None,
    prefixes: tuple[str, ...] = (),
    question: str = "",
    driven: Collection[tuple[str, str]] = (),
    workloads: Mapping[str, Collection[str]] | None = None,
) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """The rows :func:`measured_block` lists, each with its run, in its order."""
    # A route the question writes names no function: read as names, the verb
    # and path of ``GET /api/projects`` named every ``get`` and ``projects`` row.
    # Nor does a named workload's mention (:func:`_without_workloads`).
    workloads = workloads or {}
    text = _without_workloads(_ROUTE_ASKED.sub(" ", question), workloads)
    words = {w.lower() for w in _NAME.findall(text)}
    asked = _asked_routes(question)
    groups = _PROFILE_GROUPS if workloads else _GROUPS
    candidates = list(
        enumerate(
            (row, run)
            for row, run in _rows_in_scope(view or {}, prefixes, groups)
            if not workloads or run.get("workload_name") in workloads
        )
    )
    route_rows = _route_rows(candidates, asked, driven, words, prefixes)
    if route_rows is None:
        return []
    candidates, driven = route_rows

    def under(row: dict[str, Any]) -> bool:
        return (row["run_id"], row["symbol_id"]) in driven

    # Stable: the reader's order holds within each part. A route the question
    # writes leads, then the rows its handler drives (the question is about
    # that route: its path and parameters are not function names); a named
    # function outranks a named file, so a file with many rows never crowds it out.
    candidates.sort(
        key=lambda item: (
            not _names_route(item[1][0], asked),
            not under(item[1][0]),
            _named_rank(item[1][0]["symbol_id"], words),
        )
    )
    kept = candidates[:MEASURED_ANSWER_ROWS]
    kept.sort(
        key=lambda item: (
            not _names_route(item[1][0], asked),
            not under(item[1][0]),
            not _names_function(item[1][0]["symbol_id"], words),
            item[0],
        )
    )
    return [pair for _, pair in kept]


def _block(
    picked: list[tuple[dict[str, Any], dict[str, Any]]], *, tests_lead: bool = False
) -> dict[str, Any]:
    """The ``measured`` block of the *picked* rows: each row, each run once
    (*tests_lead*: a named workload's, :func:`_run`)."""
    runs = {run["run_id"]: _run(run, tests_lead=tests_lead) for _, run in picked if run}
    # One run is named once, on the run; several keep each row's run id.
    several = len(runs) > 1
    if several:
        for run_id, run in runs.items():
            run["run_id"] = run_id
    return {
        "rows": [_row(row, keep_run=several) for row, _ in picked],
        "runs": list(runs.values()),
        "more": _MORE,
    }


def _route_rows(
    candidates: list[tuple[int, tuple[dict[str, Any], dict[str, Any]]]],
    asked: set[str],
    driven: Collection[tuple[str, str]],
    words: set[str],
    prefixes: tuple[str, ...],
) -> (
    tuple[list[tuple[int, tuple[dict[str, Any], dict[str, Any]]]], Collection[tuple[str, str]]]
    | None
):
    """The *candidates* that may answer a route the question writes, and the
    rows under it: with its row, that row, the rows its handler drives
    (*driven*) and a function the question names, never another route's.
    Without its row, None unscoped (the run's other rows are not the route's:
    none stands in for it); a scope that leaves the handler out keeps the
    scope's rows in the reader's order, none under it. No route: unchanged."""
    if not asked:
        return candidates, driven
    if not any(_names_route(row, asked) for _, (row, _run) in candidates):
        return (candidates, ()) if prefixes else None
    kept = [
        item
        for item in candidates
        if _names_route(item[1][0], asked)
        or (item[1][0]["run_id"], item[1][0]["symbol_id"]) in driven
        # Another route's handler is that route's row, whatever the question names.
        or (not item[1][0].get("routes") and _names_function(item[1][0]["symbol_id"], words))
    ]
    return kept, driven


#: Least unexplained share of a route's time the clause names as the rest.
_REST_SHOWN = 0.05

#: A driver share that reads as the whole of a row's time (stored rounded),
#: as ``evidence.covering`` reads it.
_WHOLE_DRIVER = 0.999


async def _explained_clause(
    picked: list[tuple[dict[str, Any], dict[str, Any]]],
    view: dict[str, Any] | None,
    question: str,
    block: dict[str, Any],
    repo: str | None = None,
) -> str | None:
    """How much of an asked route's handler time, in the profile run it names,
    the listed rows explain, and the ranked rows not listed that the handler
    drives (``more`` lists them), so an agent that fixes one row knows whether
    the route holds more. ``None`` when the share is not known soundly
    (:func:`_explained_share`). The run is named as *block* names it (a route
    window's share is of another whole). The handler's own row in that run
    is read from its stored costs when it ranks below the rows read
    (:func:`_handler_cost`)."""
    target = _explained_target(picked, view, _asked_routes(question))
    if target is None:
        return None
    handler, run_id, listed, own = target
    own = own or await _handler_cost(repo, run_id, handler)
    shares = _explained_share(list(_rows_in_scope(view or {}, ())), own, handler, listed)
    if shares is None:
        return None
    named, other, run_id = shares
    clause = (
        f"In profile run `{_shown_run_id(run_id, block, view)}`, named rows explain "
        f"about {named:.0%} of this route's handler time"
    )
    rest = 1 - named - other >= _REST_SHOWN
    if other >= _REST_SHOWN:
        clause += f"; other ranked rows under it hold about {other:.0%} more (`more`)"
        clause += ", and the rest is not attributed to a function named here" if rest else ""
    elif rest:
        clause += "; the rest is not attributed to a function named here"
    return f"{clause}."


def _shown_run_id(run_id: str, block: dict[str, Any], view: dict[str, Any] | None) -> str:
    """*run_id* as *block* shows it (:func:`_short_run_ids`); a run the block
    does not list is cut the same way against every run *view* lists."""
    shown = [r["run_id"] for r in block["runs"] if run_id.startswith(r.get("run_id") or "-")]
    if shown:
        return shown[0]
    others = _listed_run_ids(view) - {run_id}
    width = max([_RUN_ID_CHARS] + [len(os.path.commonprefix([run_id, o])) + 1 for o in others])
    return run_id[:width]


def _explained_target(
    picked: list[tuple[dict[str, Any], dict[str, Any]]],
    view: dict[str, Any] | None,
    asked: set[str],
) -> tuple[str, str, list[dict[str, Any]], dict[str, Any] | None] | None:
    """The asked route's handler, the one profile run its share is read in,
    the listed profile rows, and the handler's own row in that run when the
    reader ranked it (else ``None``, read by :func:`_handler_cost`).

    ``None`` when no share is sound: not one handler, or its route row not
    listed, a handler whose route windows served other routes than the one
    asked (its time is not that route's alone), listed rows from several runs
    or from a statement window, or a profile run of another workload than the
    route window's (another load); with no profile row listed, not exactly
    one profile run of that workload."""
    pairs = list(_rows_in_scope(view or {}, ()))
    found = _route_handler(pairs, asked)
    # A scope that leaves the route's row out names no handler: its self time is not named.
    if found is None or not any(_names_route(row, asked) for row, _ in picked):
        return None
    handler, workloads = found
    listed = [row for row, _ in picked if not row.get("routes")]
    run_id = _target_run(view, workloads, listed)
    if run_id is None:
        return None
    own = [r for r, _ in pairs if r["run_id"] == run_id and r["symbol_id"] == handler]
    return handler, run_id, listed, next((r for r in own if _profile_row(r)), None)


def _target_run(
    view: dict[str, Any] | None, workloads: set[Any], listed: list[dict[str, Any]]
) -> str | None:
    """The one profile run of the route window's *workloads* the *listed*
    rows come from (with none listed, the one such run the view lists); None
    when there is not exactly one, or a listed row is a statement window's."""
    if not all(_profile_row(row) and not row.get("relationship") for row in listed):
        return None
    profile_runs = _profile_runs(view, workloads)
    runs = {row["run_id"] for row in listed} or profile_runs
    return next(iter(runs)) if len(runs) == 1 and runs <= profile_runs else None


def _profile_runs(view: dict[str, Any] | None, workloads: set[Any]) -> set[str]:
    """The profile runs *view* lists of *workloads* (``measured``, the profile group)."""
    runs = ((view or {}).get("measured") or {}).get("runs") or ()
    return {r["run_id"] for r in runs if r.get("run_id") and {r.get("workload_name")} == workloads}


async def _handler_cost(repo: str | None, run_id: str, handler: str) -> dict[str, Any] | None:
    """The handler's own row in profile run *run_id* from its stored costs
    (``crud.run_cost_shares``): ``run_id``, ``share`` (self) and ``inclusive``,
    the same shares of the run a ranked row carries. ``None`` when the run
    stores none for it, or the read fails (the answer stands without it)."""
    from repowise.core.persistence.crud import run_cost_shares
    from repowise.core.persistence.database import get_session
    from repowise.server.mcp_server._helpers import _get_repo, _resolve_repo_context

    try:
        ctx = await _resolve_repo_context(repo)
        async with get_session(ctx.session_factory) as session:
            repo_id = (await _get_repo(session)).id
            shares = await run_cost_shares(session, repo_id, run_id, handler)
    except Exception:
        _log.debug("get_answer: the route handler's cost row skipped", exc_info=True)
        return None
    if shares is None:
        return None
    return {"run_id": run_id, "share": shares[0], "inclusive": shares[1]}


def _explained_share(
    pairs: list[tuple[dict[str, Any], dict[str, Any]]],
    own: dict[str, Any] | None,
    handler: str,
    listed: list[dict[str, Any]],
) -> tuple[float, float, str] | None:
    """The share of the handler's time in its profile run (*own*, its row
    there) that the listed rows hold, that the run's other ranked rows it
    drives whole hold, and that run's id: the handler's own self time (the
    route row names it) plus the self time of each listed profile row the
    handler drives whole (``caller_shares``), over the handler's inclusive
    time in that run. Every share is of the one run, so no denominator mixes
    windows. A driver's share is of a row's inclusive time, so only a whole
    one says all of the row's self time is under the handler. ``None``
    without *own*, or when a listed row is not driven whole by the handler.
    Ceiling: "other ranked rows" are the rows read (ten per run)."""
    named = _held_share(own, listed, handler) if own else None
    if own is None or named is None:
        return None
    other = _unlisted_share(pairs, own, handler, listed)
    return (named, other, own["run_id"]) if named + other <= 1.01 else None


def _profile_row(row: dict[str, Any]) -> bool:
    """Whether *row* is a profile run's (not a route's or statements' window)."""
    return not row.get("routes") and not row.get("statements")


def _unlisted_share(
    pairs: list[tuple[dict[str, Any], dict[str, Any]]],
    own: dict[str, Any],
    handler: str,
    listed: list[dict[str, Any]],
) -> float:
    """The self time of the run's ranked rows the handler drives whole that
    are not listed, over the handler's inclusive time (*own*)."""
    shown = {row["symbol_id"] for row in listed} | {handler}
    held = sum(
        row["share"]
        for row, _ in pairs
        if row["run_id"] == own["run_id"]
        and row["symbol_id"] not in shown
        and _profile_row(row)
        and _drives_whole(row, handler)
    )
    return held / own["inclusive"]


def _route_handler(
    pairs: list[tuple[dict[str, Any], dict[str, Any]]], asked: set[str]
) -> tuple[str, set[Any]] | None:
    """The one handler of the one *asked* route and the workload of its route
    windows, when its windows served that route alone; None otherwise.
    Ceiling: read over the rows read (ten per run), so a second handler a
    window joined the route to below them is not seen, and runs are matched
    by workload name (the reader keys workloads by name, not environment)."""
    rows = [(row, run) for row, run in pairs if _names_route(row, asked)]
    handlers = {row["symbol_id"] for row, _ in rows}
    served = {_route_key(r) for row, _ in rows for r in row["routes"].get("routes") or ()}
    workloads = {run.get("workload_name") for _, run in rows}
    # One route asked: a handler serving two asked routes has no one route's time.
    if len(asked) != 1 or len(handlers) != 1 or served != asked or len(workloads) != 1:
        return None
    return next(iter(handlers)), workloads


def _held_share(own: dict[str, Any], listed: list[dict[str, Any]], handler: str) -> float | None:
    """:func:`_explained_share` over the handler's own profile row *own*."""
    whole, held = own.get("inclusive"), own.get("share")
    if not isinstance(whole, int | float) or whole <= 0 or not isinstance(held, int | float):
        return None
    for row in listed:
        if row["symbol_id"] == handler:
            continue
        if not _drives_whole(row, handler):
            return None
        held += row["share"]
    share = held / whole
    # Wholly driven rows' self time sits under the handler, so the sum stays
    # within its whole but for a driver share stored rounded (``_WHOLE_DRIVER``);
    # past that, the rows are not this handler's time and nothing is said.
    return min(share, 1.0) if share <= 1.01 else None


def _drives_whole(row: dict[str, Any], handler: str) -> bool:
    """Whether *handler* drives all of profile *row*'s time (``caller_shares``),
    so all of its self time is under the handler, and the row has a share."""
    drives = (row.get("caller_shares") or {}).get(handler)
    return (
        isinstance(drives, int | float)
        and drives >= _WHOLE_DRIVER
        and isinstance(row.get("share"), int | float)
    )


def _short_run_ids(block: dict[str, Any], listed: Collection[str] = ()) -> None:
    """Name each run of *block* by its id's first :data:`_RUN_ID_CHARS`
    characters, on the run and on its rows: the start of the ``run_id``
    ``get_health(include=["performance"])`` lists. When a shown id shares
    those with another id the reply shows or *listed* holds (every run the
    reader lists), every shown id gets one character past the longest such
    share, so a short id starts exactly one listed run's id."""
    shown = [run["run_id"] for run in block["runs"] if "run_id" in run]
    others = {*shown, *listed}
    width = max(
        [_RUN_ID_CHARS]
        + [len(os.path.commonprefix([i, o])) + 1 for i in shown for o in others if o != i]
    )
    for item in (*block["runs"], *block["rows"]):
        if "run_id" in item:
            item["run_id"] = item["run_id"][:width]


def _listed_run_ids(view: dict[str, Any] | None) -> set[str]:
    """Every run id *view* lists, in any group."""
    return {
        run["run_id"]
        for found in (view or {}).values()
        if isinstance(found, dict)
        for run in found.get("runs") or ()
        if isinstance(run, dict) and run.get("run_id")
    }


def _named_rank(symbol_id: str, words: set[str]) -> int:
    """0 when *words* name the function (its last name part), 1 its file (the stem), else 2."""
    if _names_function(symbol_id, words):
        return 0
    stem = symbol_id.partition("::")[0].rsplit("/", 1)[-1].split(".", 1)[0].lower()
    return 1 if stem and stem in words else 2


def _names_function(symbol_id: str, words: set[str]) -> bool:
    """Whether *words* name the function itself (its last name part)."""
    qualified = symbol_id.partition("::")[2]
    leaf = re.split(r"[.:]+", qualified)[-1].lower() if qualified else ""
    return leaf not in ("", "<module>") and leaf in words


def _rows_in_scope(
    view: dict[str, Any], prefixes: tuple[str, ...], groups: tuple[str, ...] = _GROUPS
) -> Iterator[tuple[dict[str, Any], dict[str, Any]]]:
    """Each ranked row under *prefixes* with the run it came from, group by group."""
    from repowise.core.ingestion.symbol_identity import file_of_symbol

    for group in groups:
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


def _run(run: dict[str, Any], *, tests_lead: bool = False) -> dict[str, Any]:
    """The run a row came from: its workload, age, how to check a fix and,
    when repo code barely explains its time, the run's note saying so. A run
    listed in place of its workload's newer run, which ranks nothing, names
    that run (``newer_run``: when, why and its note), so the rows read as an
    older run's. With *tests_lead* (the question names the workload) a
    unit-test run's tests are how to check it (``run_verify``)."""
    from repowise.core.evidence.action_row import run_verify
    from repowise.core.evidence.payloads import newer_run_brief

    out = {"workload": run.get("workload_name"), "age_days": run.get("age_days")}
    verify = run_verify(run, tests_lead=tests_lead)
    if verify:
        out["verify"] = verify
    for key in ("note", "changed_since"):
        if run.get(key):
            out[key] = run[key]
    if run.get("newer_run"):
        out["newer_run"] = newer_run_brief(run["newer_run"])
    return out


def _row_name(row: dict[str, Any]) -> str:
    """A row's function, or the relationship whose own loads a statement row's are."""
    if row.get("relationship"):
        return f"relationship `{row['relationship']}`"
    return f"`{row['symbol_id']}`"


def _lead_sentence(block: dict[str, Any]) -> str:
    """``Measured by stored runtime evidence: `fn` 60%, `g` 12% of `workload` ...``
    (a relationship's row: ``relationship `Owner.attr` 3%``)."""
    runs = block["runs"]
    workload = {run.get("run_id"): run["workload"] for run in runs}
    # One workload is named once, last, even across runs (a route window and a
    # profile of the same load); rows of different workloads each name theirs.
    names = {run["workload"] for run in runs}
    one = next(iter(names)) if len(names) == 1 else None
    parts = []
    for row in block["rows"]:
        share = row.get("share")
        cost = f" {share:.0%}" if isinstance(share, int | float) else ""
        name = None if one else workload.get(row.get("run_id"))
        where = f" of `{name}`" if name else ""
        parts.append(f"{_row_name(row)}{cost}{where}")
    tail = f" of `{one}`" if one else ""
    return f"Measured by stored runtime evidence: {', '.join(parts)}{tail} (rows in `measured`)."


__all__ = [
    "MEASURED_ANSWER_ROWS",
    "attach_measured",
    "measured_block",
    "route_verbs",
    "wants_measured",
]
