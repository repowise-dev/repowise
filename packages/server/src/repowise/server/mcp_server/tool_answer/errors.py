"""Lead an answer about production failures with the stored error groups.

A question about what fails in production, why a route returns 500, or what
a named function throws has a measured answer when production error runs are
stored (``error_event``: Sentry, OpenTelemetry): the groups, with the function
each was raised in, its route, the sample's release and the tests covering
that function. Retrieval never surfaces them, so without this an agent reads
the code and guesses.

Read at request time from ``crud.error_groups`` (each error workload's newest
run), like ``measured``: a cached reply still carries the newest window. The
intent rule is narrow (:func:`wants_errors`), and a question that names a
subject (a route, a function, an exception type) is answered only from the
groups that subject matches; when none matches, nothing is added. With no
error run stored, or a question of another kind, the reply is byte-identical.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping, Sequence
from typing import Any

from repowise.core.ingestion.symbol_identity import file_of_symbol
from repowise.server.mcp_server._error_groups import (
    ERRORS_MORE,
    counts,
    group_brief,
    release_note,
    route_of,
    runs_of,
    tests_of,
)
from repowise.server.mcp_server.tool_answer.measured import _ROUTE_ASKED, _route_key

_log = logging.getLogger(__name__)

#: Groups an answer leads with; ``get_health(include=["errors"])`` lists the rest.
ERRORS_ANSWER_GROUPS = 3

#: A failure word: what an error tracker records.
_FAIL = (
    r"(?:fail(?:s|ed|ing|ures?)?|errors?|errored|erroring|exceptions?|crash(?:es|ed|ing)?"
    r"|throw(?:s|n|ing)?|threw|rais(?:e|es|ed|ing)|panic(?:s|ked|king)?|5\d\ds?|5xx)"
)

#: Where and when the failure was seen: production, live traffic, real users,
#: at runtime, since a deploy, in the stored groups. ``production`` counts as
#: an adjective too (``the production import job``), except where it names
#: where code is shipped or configured (:data:`_NOT_RUNTIME`).
_RUNTIME = (
    r"(?:\bprod(?:uction)?\b|\b(?:in|on|from|at|for)\s+(?:the\s+)?live\b"
    r"|\bfor\s+(?:real|live)\s+users\b|\bat\s+runtime\b|\blive\s+(?:traffic|requests?)\b"
    r"|\bruntime\s+(?:errors?|exceptions?|failures?|crash(?:es)?)\b"
    r"|\b(?:users?|people|customers)\s+(?:are\s+|were\s+|keep\s+)?(?:still\s+)?"
    r"(?:hit(?:ting)?|seeing|saw|affected|impacted|getting|running\s+into)\b"
    r"|\bsince\s+(?:the\s+|our\s+|last\s+|yesterday'?s\s+|today'?s\s+)?(?:deploy|release|rollout)\b"
    r"|\bdeployed\s+(?:release|version|instance|build)\b|\bstored\s+(?:error\s+)?groups?\b)"
)

#: ``production`` naming a deploy target or a setting: not where something failed.
_NOT_RUNTIME = re.compile(
    r"\b(?:to|into|reach(?:es|ed|ing)?|before|deploy(?:s|ed|ing)?|ship(?:s|ped|ping)?)\s+"
    r"(?:the\s+)?prod(?:uction)?\b"
    r"|\bprod(?:uction)?\s+(?:config\w*|settings?|build|bundle|deploy\w*|env(?:ironment)?s?|"
    r"database|db|url|logging|log\s+levels?|variables?|secrets?|mode|dependenc\w+)\b",
    re.IGNORECASE,
)

#: A question about code run somewhere else (a test, CI, staging, a laptop):
#: not production, even when it names production beside it ("500 in staging
#: but not in production").
_ELSEWHERE = re.compile(
    r"\b(?:tests?|testing|unit|integration|ci|pipeline|locally|local|staging|dev|"
    r"development|mock(?:s|ed)?|lint(?:er)?|compiler)\b",
    re.IGNORECASE,
)

#: What a route question needs to be about a failure: a status, a crash, a
#: throw. ``errors`` alone stays out (``how does GET /x handle errors``).
_ROUTE_FAIL = re.compile(
    r"\b(?:5\d\ds?|5xx|fail(?:s|ed|ing|ures?)?|crash(?:es|ed|ing)?|throw(?:s|n|ing)?|threw"
    r"|rais(?:e|es|ed|ing)|exceptions?|panic(?:s|ked|king)?)\b",
    re.IGNORECASE,
)

#: A route a question writes, any verb case or none (``get /api/orders``, ``/api/orders``).
_ROUTE = re.compile(
    r"(?:\b(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\s+)?(?<![\w.`/])"
    r"(/[A-Za-z0-9_{}:<>\[\].-]+(?:/[A-Za-z0-9_{}:<>\[\].-]*)*)",
    re.IGNORECASE,
)

#: A word written as code (``login``): it names a function whatever its shape.
_QUOTED = re.compile(r"`([^`\s]+)`")

#: A failure word, or an exception type the question names (``NullPointerException``).
_FAIL_RE = re.compile(rf"\b{_FAIL}\b|\b[A-Z]\w*(?:Error|Exception)\b", re.IGNORECASE)
_RUNTIME_RE = re.compile(_RUNTIME, re.IGNORECASE)

#: ``what does X throw``, ``which exceptions does X raise``, ``why does X
#: raise``, ``why is KeyError raised``: the subject is the named function or
#: type, and a group leads only when one matches it.
_THROWS = re.compile(
    r"\b(?:what|which|why)\b(?:\s+(?:exceptions?|errors?|kind\s+of\s+(?:errors?|exceptions?)))?"
    r"\s+(?:does|do|did|can|could|might|will|would|is|are|was)\s+(?P<subject>`?[\w.:#]+`?(?:\s+`?[\w.:#]+`?)?)"
    r"\s+(?:throw|raise|thrown|raised|throwing|raising|panic|fail\s+with)\b",
    re.IGNORECASE,
)

#: A file a question names: a path (``app/jobs/sync_job.rb``) is a subject,
#: its groups the file's; a bare file name (``page.tsx``, also ``Next.js``)
#: names no function and is left out.
_FILE_TOKEN = re.compile(r"[\w./()\[\]@-]*\w\.[A-Za-z]\w*")

#: A word shaped like an identifier (``parse_invoice``, ``loadProfile``,
#: ``Cart.add``, ``OrdersController#update``): a plain word (``checkout``,
#: ``load``) also names a concept, so it names a function only where
#: :data:`_THROWS` puts it.
_IDENTIFIER = re.compile(
    r"[A-Za-z_]\w*(?:(?:[.#]|::)[A-Za-z_]\w*)+|[A-Za-z_]\w*_\w+|[A-Za-z_]*[a-z][A-Z]\w*"
)
_WORD = re.compile(r"[A-Za-z_][\w.:#]*")
_SEGMENTS = re.compile(r"[.#]|::")

#: An exception type by its shape (``KeyError``, ``SQLException``,
#: ``Mysql2::Error::ConnectionError``).
_TYPE_SHAPED = re.compile(r"\b(?:[A-Za-z_]\w*(?:::|\.))*[A-Z]\w*(?:Error|Exception)\b")


def wants_errors(question: str) -> bool:
    """Whether *question* asks what fails in production, why a route fails,
    or what a named function throws."""
    if not question:
        return False
    if _ELSEWHERE.search(question):
        return False
    if _THROWS.search(question):
        return True
    if _RUNTIME_RE.search(_NOT_RUNTIME.sub(" ", question)):
        return bool(_FAIL_RE.search(question))
    return bool(_ROUTE_ASKED.search(question) and _ROUTE_FAIL.search(question))


def _last(name: str) -> str:
    """A qualified name's last part, lowercased (``Mysql2::Error::ConnectionError``
    -> ``connectionerror``, ``Cart.add`` -> ``add``)."""
    return _SEGMENTS.split(name)[-1].lower()


def _is_code_file(token: str) -> bool:
    from repowise.core.ingestion.languages.registry import REGISTRY

    return "." + token.rsplit(".", 1)[-1].lower() in REGISTRY.all_code_extensions()


def _routes_in(text: str) -> tuple[set[tuple[str | None, str]], str]:
    """Each route *text* writes, ``(METHOD or None, template)``, any verb case
    (``get /api/orders``) or none (``/api/orders``), and *text* without them."""
    found = {
        ((m or "").upper() or None, _route_key(f"GET {p.rstrip('.?')}").partition(" ")[2])
        for m, p in _ROUTE.findall(text)
    }
    return found, _ROUTE.sub(" ", text)


def _asked(question: str) -> tuple[set[tuple[str | None, str]], set[str], set[str]]:
    """The routes, paths and names *question* writes: each repository path
    (a file the registry reads), each route, then every identifier-shaped or
    backticked word and the subject of ``what does X throw`` whatever its
    shape."""
    files = [t for t in _FILE_TOKEN.findall(question) if _is_code_file(t)]
    text = question
    for token in files:
        text = text.replace(token, " ")
    routes, text = _routes_in(text)
    names = set(_IDENTIFIER.findall(text)) | set(_TYPE_SHAPED.findall(text))
    names |= {w for quoted in _QUOTED.findall(text) for w in _WORD.findall(quoted)}
    for match in _THROWS.finditer(text):
        names.update(_WORD.findall(match.group("subject")))
    paths = {f.strip("`").removeprefix("./") for f in files if "/" in f}
    return routes, paths, names


def pick_groups(question: str, groups: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """The groups that answer *question*, most users first.

    Each subject it names must match: a route (``GET /x``, ``/x``) the
    sample's route, a path the file of the function the error was raised in
    (or of the route's handler), an exception type the group's, a function
    the one it was raised in or its handler (a qualified name, ``Cart.add``,
    by every part it writes). A subject named and matched by no group leaves
    nothing (another group never stands in for it). A question naming no
    subject (``what fails in production``) is answered by every group."""
    routes, paths, names = _asked(question)
    picked = _on_routes(groups, routes) if routes else list(groups)
    if paths:
        picked = [g for g in picked if _in_paths(g, paths)]
    stored = {_last(g["type"]) for g in groups}
    types = {n for n in names if _last(n) in stored or _TYPE_SHAPED.fullmatch(n)}
    if types:
        wanted = {_last(t) for t in types}
        picked = [g for g in picked if _last(g["type"]) in wanted]
    named = names - types
    if named:
        # A function the question names is its subject: no group of it
        # answers nothing, whatever other groups the window holds.
        picked = [g for g in picked if _names(g, named)]
    return picked


def _on_routes(
    groups: Sequence[Mapping[str, Any]], asked: set[tuple[str | None, str]]
) -> list[Mapping[str, Any]]:
    """The groups whose sample route is one *asked* writes: the same template,
    or a concrete path (``/api/users/42``) a stored template's parameter takes
    (``/api/users/{id}``); a route asked without a verb takes any. A route
    stored as written wins over a template that would also take it
    (``/users/me`` over ``/users/{id}``)."""
    keyed = [(g, _route_key(r).partition(" ")) for g in groups if (r := route_of(g))]
    exact = [g for g, (m, _, p) in keyed if any(p == ap and am in (None, m) for am, ap in asked)]
    if exact:
        return exact
    return [
        g for g, (m, _, p) in keyed if any(am in (None, m) and _takes(p, ap) for am, ap in asked)
    ]


def _takes(template: str, concrete: str) -> bool:
    """Whether route path *template* (``/a/{param}``) takes *concrete*."""
    ours, theirs = template.strip("/").split("/"), concrete.strip("/").split("/")
    return len(ours) == len(theirs) and all(
        a == b or (a == "{param}" and b) for a, b in zip(ours, theirs, strict=True)
    )


def _in_paths(group: Mapping[str, Any], paths: set[str]) -> bool:
    """Whether *group* was raised in, or handled by, a function of one of *paths*."""
    files = {file_of_symbol(sid) for sid in (group["raised_in"], group["handler"]) if sid}
    return any(f == p or f.endswith(f"/{p}") for f in files for p in paths)


def _names(group: Mapping[str, Any], names: set[str]) -> bool:
    """Whether one of *names* names the function *group* was raised in or its handler."""
    return any(
        sid and any(_name_of(sid, n) for n in names)
        for sid in (group["raised_in"], group["handler"])
    )


def _name_of(symbol_id: str, name: str) -> bool:
    """Whether *name* (``login``, ``AuthService.login``, ``service.login``)
    names *symbol_id*: every part it writes is the id's own last parts, the
    file's stem standing before a module-level function."""
    path, _, qualified = symbol_id.partition("::")
    stem = path.rsplit("/", 1)[-1].split(".", 1)[0]
    held = [p.lower() for p in [stem, *_SEGMENTS.split(qualified)] if p]
    asked = [p.lower() for p in _SEGMENTS.split(name) if p]
    return bool(asked) and held[-len(asked) :] == asked


def errors_block(
    found: Mapping[str, Any], picked: Sequence[Mapping[str, Any]], tests: Mapping[str, Any]
) -> dict[str, Any]:
    """The ``errors`` block: up to :data:`ERRORS_ANSWER_GROUPS` of *picked*,
    the runs they come from, and where the rest are."""
    shown = list(picked[:ERRORS_ANSWER_GROUPS])
    runs = {r["run_id"]: r for r in found["runs"]}
    block: dict[str, Any] = {
        "groups": [group_brief(g, tests.get(g["raised_in"]), runs=runs) for g in shown],
        "runs": runs_of(found, shown),
    }
    note = release_note(shown)
    if note:
        block["note"] = note
    block["more"] = ERRORS_MORE
    return block


def lead_sentence(block: Mapping[str, Any]) -> str:
    """``Stored production errors: `KeyError` raised in `app/x.py::f` (812
    events, 97 users) on `GET /x`; ... (groups in `errors`).``"""
    parts = []
    for g in block["groups"]:
        seen = counts({"count": g["events"], "users": g.get("users")})
        if g["raised_in"]:
            text = f"`{g['type']}` raised in `{g['raised_in']}` ({seen})"
        else:
            text = f"`{g['type']}` ({seen}; function not placed: {g['reason']})"
        route = f" on `{g['route']}`" if g.get("route") else ""
        parts.append(f"{text}{route}")
    windows = sorted({r["window"] for r in block["runs"]})
    over = f" over {windows[0]}" if len(windows) == 1 else ""
    return f"Stored production errors{over}: {'; '.join(parts)} (groups in `errors`)."


async def attach_errors(
    payload: dict[str, Any], repo: str | None, question: str, scope: str | None = None
) -> None:
    """Lead *payload* with the stored error groups when *question* asks about
    production failures and a stored group answers it. Never raises: the
    answer stands without them."""
    if repo == "all" or payload.get("error") or not wants_errors(question):
        return
    try:
        block = await _read_block(repo, question, scope)
    except Exception:
        _log.debug("get_answer: error groups skipped", exc_info=True)
        return
    if block is None:
        return
    answer = payload.get("answer")
    if isinstance(answer, str):
        lead = lead_sentence(block)
        payload["answer"] = f"{lead} {answer}" if answer else lead
    rebuilt: dict[str, Any] = {}
    for key, value in payload.items():
        rebuilt[key] = value
        if key == "answer":
            rebuilt["errors"] = block
    rebuilt.setdefault("errors", block)
    payload.clear()
    payload.update(rebuilt)


async def _read_block(repo: str | None, question: str, scope: str | None) -> dict[str, Any] | None:
    from repowise.core.evidence.error_payload import most_users
    from repowise.core.persistence.crud import error_groups
    from repowise.core.persistence.database import get_session
    from repowise.server.mcp_server._helpers import _get_repo, _resolve_repo_context

    ctx = await _resolve_repo_context(repo)
    async with get_session(ctx.session_factory) as session:
        repo_id = (await _get_repo(session)).id
        found = await error_groups(session, repo_id)
        if found is None:
            return None
        ranked = sorted(found["groups"], key=most_users)
        picked = pick_groups(question, _in_scope(ranked, scope))
        if not picked:
            return None
        tests = await tests_of(session, repo_id, picked[:ERRORS_ANSWER_GROUPS])
    return errors_block(found, picked, tests)


def _in_scope(groups: Sequence[Mapping[str, Any]], scope: str | None) -> list[Mapping[str, Any]]:
    """The groups raised in, or handled by, a function under *scope*'s path
    prefixes (comma-separated, as ``get_answer`` takes them; ``.`` is the
    whole repository). Ceiling: read as plain path prefixes; a scope
    ``resolve_scope`` would widen (a module alias) keeps only the groups
    under its literal paths."""
    prefixes = [p.strip().strip("/") for p in (scope or "").split(",")]
    prefixes = [p.removeprefix("./") for p in prefixes if p and p != "."]
    if not prefixes:
        return list(groups)
    return [
        g
        for g in groups
        if any(
            sid
            and (f := file_of_symbol(sid))
            and any(f == p or f.startswith(f"{p}/") for p in prefixes)
            for sid in (g["raised_in"], g["handler"])
        )
    ]


__all__ = [
    "ERRORS_ANSWER_GROUPS",
    "attach_errors",
    "errors_block",
    "lead_sentence",
    "pick_groups",
    "wants_errors",
]
