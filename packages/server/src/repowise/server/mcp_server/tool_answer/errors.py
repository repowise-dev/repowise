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
from typing import Any, NamedTuple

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
from repowise.server.mcp_server._tool_selection import tool_listed
from repowise.server.mcp_server.tool_answer.measured import _ROUTE_ASKED, _route_key

_log = logging.getLogger(__name__)

#: Groups an answer leads with; ``get_health(include=["errors"])`` lists the rest.
ERRORS_ANSWER_GROUPS = 3

#: Failure said in plain words: ``what went wrong``, ``broke``, ``is broken``,
#: ``blew up``. ``breaking`` (changes) and ``breaks`` (page breaks) name other
#: things, and ``broken`` alone a state (``a broken link``).
_WENT_WRONG = (
    r"(?:went|go(?:es|ing|ne)?)\s+wrong|broke|(?:is|are|was|were|got|been)\s+broken"
    r"|(?:blew|blow(?:s|ing|n)?)\s+up"
)

#: A native crash signal (``SIGSEGV``, ``sigabrt``): what a crash reporter
#: records as the type, so it is also always a type subject (:data:`_TYPE_SHAPED`).
#: The POSIX names only: ``SIG`` alone also starts ``signal``, ``sigma``, ``sight``.
_SIGNAL = (
    r"SIG(?:ABRT|SEGV|FPE|ILL|BUS|TRAP|KILL|TERM|INT|QUIT|HUP|PIPE|ALRM|SYS|USR[12]"
    r"|XCPU|XFSZ|STKFLT|IOT|EMT)"
)

#: A failure word: what an error tracker records.
_FAIL = (
    r"(?:fail(?:s|ed|ing|ures?)?|errors?|errored|erroring|exceptions?|crash(?:es|ed|ing)?"
    rf"|throw(?:s|n|ing)?|threw|rais(?:e|es|ed|ing)|panic(?:s|ked|king)?|5\d\ds?|5xx|{_WENT_WRONG}"
    rf"|{_SIGNAL})"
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
    rf"|rais(?:e|es|ed|ing)|exceptions?|panic(?:s|ked|king)?|{_WENT_WRONG})\b",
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
#: its groups the file's; so is a bare file name (``VisitController.java``),
#: matched by the file's name wherever it is.
_FILE_TOKEN = re.compile(r"[\w./()\[\]@-]*\w\.[A-Za-z]\w*")

#: A directory a question writes (``anitya/lib/``, ``src/billing/api``,
#: `` `src/billing` ``): a relative path that names no code file and is not a
#: route (a route starts with ``/``). One slash, unquoted and without a
#: trailing one, is prose (``and/or``, ``I/O``, ``client/server``), not a path,
#: unless it is where something failed (``under src/payments``).
_DIR_TOKEN = re.compile(
    r"`([A-Za-z_][\w.-]*(?:/[\w.-]+)+/?)`"
    r"|(?<![\w./:`-])(?:\./)?([A-Za-z_][\w.-]*(?:/[\w.-]+){2,}/?|[A-Za-z_][\w.-]*(?:/[\w.-]+)?/)"
    r"(?![\w/`])"
    r"|\b(?i:in|under|inside|within|from)\s+(?:the\s+)?(?:\./)?([A-Za-z_][\w.-]*/[\w-]+)(?![\w/`])"
)

#: A package, module or directory named in words (``in the system package``,
#: ``from the `anitya.lib.versions` module``): its name is a subject, the
#: groups raised in a file under a directory (or of a stem) of that name.
#: A plural (``the failing modules``) names one only written as a name
#: (backticked or dotted).
_CONTAINER = re.compile(
    r"\b(?:in|inside|within|under|from|of)\s+(?:the\s+|our\s+|its\s+|this\s+)?"
    r"(?:[\w.-]+\s+){0,3}?`?([\w.:-]+)`?\s+"
    r"(?:(package|module|directory|folder|namespace|crate)|packages|modules|directories"
    r"|folders|namespaces|crates)\b",
    re.IGNORECASE,
)
#: Words that stand before ``modules`` without naming one (``of our modules``).
_NOT_A_CONTAINER = frozenset(
    [
        "the",
        "our",
        "its",
        "this",
        "these",
        "those",
        "a",
        "an",
        "all",
        "any",
        "some",
        "which",
        "what",
        "each",
        "every",
        "my",
        "your",
        "their",
    ]
)
_PATH_PARTS = re.compile(r"[./]|::")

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
#: ``Mysql2::Error::ConnectionError``), or a native crash signal (``SIGSEGV``).
_TYPE_SHAPED = re.compile(
    rf"\b(?:[A-Za-z_]\w*(?:::|\.))*[A-Z]\w*(?:Error|Exception)\b|\b(?i:{_SIGNAL})\b"
)

#: Each word a question writes, as a stored type would be written
#: (``SIGABRT``, ``*runtime.TypeAssertionError``, ``Mysql2::Error``).
_TYPE_WORD = re.compile(r"\*?[A-Za-z_$][\w$]*(?:(?:\.|::)[A-Za-z_$][\w$]*)*")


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


#: A route the question writes: ``(METHOD or None, template in the join's
#: form, the path as written)``.
_AskedRoute = tuple[str | None, str, str]


def _routes_in(text: str) -> tuple[set[_AskedRoute], str]:
    """Each route *text* writes, any verb case (``get /api/orders``) or none
    (``/api/orders``), and *text* without them."""
    found = set()
    for m, p in _ROUTE.findall(text):
        written = p.rstrip(".?")
        key = _route_key(f"GET {written}").partition(" ")[2]
        found.add(((m or "").upper() or None, key, written))
    return found, _ROUTE.sub(" ", text)


class _Subjects(NamedTuple):
    """What a question names, each kind a filter every picked group passes."""

    routes: set[_AskedRoute]
    #: Repository paths: a file path, a bare file name, a directory (``a/b/``).
    paths: set[str]
    #: Directory or stem names, each a run of path parts (``system``,
    #: ``anitya.lib.versions`` as ``("anitya", "lib", "versions")``).
    containers: set[tuple[str, ...]]
    names: set[str]
    #: The question without the routes, paths and containers it writes.
    prose: str


def _asked(question: str) -> _Subjects:
    """The routes, paths, containers and names *question* writes: each file
    (a path or a bare name the registry reads) and directory, each package or
    module named in words, each route, then every identifier-shaped or
    backticked word and the subject of ``what does X throw`` whatever its
    shape."""
    files = [t for t in _FILE_TOKEN.findall(question) if _is_code_file(t)]
    text = question
    for token in files:
        text = text.replace(token, " ")
    paths = {f.strip("`").removeprefix("./") for f in files}
    for match in _DIR_TOKEN.finditer(text):
        written = match.group(1) or match.group(2) or match.group(3)
        paths.add(written.removeprefix("./").rstrip("/") + "/")
    text = _DIR_TOKEN.sub(" ", text)
    containers = {
        tuple(p.lower() for p in _PATH_PARTS.split(m.group(1)) if p)
        for m in _CONTAINER.finditer(text)
        if m.group(1).lower() not in _NOT_A_CONTAINER
        and (m.group(2) or _PATH_PARTS.search(m.group(1)) or f"`{m.group(1)}`" in m.group(0))
    }
    containers.discard(())
    text = _CONTAINER.sub(" ", text)
    routes, text = _routes_in(text)
    names = set(_IDENTIFIER.findall(text)) | set(_TYPE_SHAPED.findall(text))
    names |= {w for quoted in _QUOTED.findall(text) for w in _WORD.findall(quoted)}
    for match in _THROWS.finditer(text):
        names.update(_WORD.findall(match.group("subject")))
    return _Subjects(routes, paths, containers, names, text)


def pick_groups(question: str, groups: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """The groups that answer *question*, most users first.

    Each subject it names must match: a route (``GET /x``, ``/x``) the
    sample's route; a file, directory, package or module the file of the
    function the error was raised in (where it failed: the handler it
    surfaced through is another file); an exception type the group's, read
    whatever its shape when a stored group has it (``SIGABRT``); a function
    the one it was raised in or its handler (a qualified name, ``Cart.add``,
    by every part it writes), a class the one it was raised in. A subject
    named and matched by no group leaves nothing (another group never stands
    in for it). A question naming no subject (``what fails in production``)
    is answered by every group."""
    asked = _asked(question)
    picked = _on_routes(groups, asked.routes) if asked.routes else list(groups)
    if asked.paths:
        picked = [g for g in picked if _in_paths(g, asked.paths)]
    if asked.containers:
        picked = [g for g in picked if _in_containers(g, asked.containers)]
    types = _types_named(asked.prose, asked.names, groups)
    if types:
        picked = [g for g in picked if _last(g["type"]) in types]
    named = {n for n in asked.names if _last(n) not in types}
    if named:
        # A function the question names is its subject: no group of it
        # answers nothing, whatever other groups the window holds.
        picked = [g for g in picked if _names(g, named)]
    return picked


def _types_named(prose: str, names: set[str], groups: Sequence[Mapping[str, Any]]) -> set[str]:
    """The exception types a question names, each as :func:`_last` reads it:
    a type-shaped name, a name whose last part a stored group's type has, and
    a word of its *prose* (routes and paths taken out: ``GET /Timeout`` names
    a route) written exactly as a stored type or its last part (``Timeout``,
    ``plainError``) unless it is all lower case (``panic``, ``error`` are
    prose)."""
    stored = {_last(g["type"]) for g in groups}
    types = {_last(n) for n in names if _last(n) in stored or _TYPE_SHAPED.fullmatch(n)}
    written = {t for g in groups for t in (g["type"].lstrip("*"), _SEGMENTS.split(g["type"])[-1])}
    words = [w.lstrip("*") for w in _TYPE_WORD.findall(prose)]
    return types | {_last(w) for w in words if w in written and not w.islower()}


def _on_routes(
    groups: Sequence[Mapping[str, Any]], asked: set[_AskedRoute]
) -> list[Mapping[str, Any]]:
    """The groups whose sample route is one *asked* writes: the route as
    written (``/project/<int:id>``, not ``/project/<name>``, though both read
    as one template), else the same template, else a concrete path
    (``/api/users/42``) a stored template's parameter takes
    (``/api/users/{id}``); a route asked without a verb takes any. A route
    stored as written wins over a template that would also take it
    (``/users/me`` over ``/users/{id}``)."""
    rows = []
    for g in groups:
        if r := route_of(g):
            method, _, written = r.partition(" ")
            rows.append((g, method, written, _route_key(r).partition(" ")[2]))
    tiers = (
        lambda row, a: row[2] == a[2],
        lambda row, a: row[3] == a[1] and _converters_take(row[2], a[2]),
        lambda row, a: _takes(row[3], a[1]) and _converters_take(row[2], a[2]),
    )
    for same in tiers:
        found = [
            row[0] for row in rows if any(a[0] in (None, row[1]) and same(row, a) for a in asked)
        ]
        if found:
            return found
    return []


#: A Werkzeug converter parameter (``<int:id>``, ``<name>``): its converter,
#: ``string`` when it names none.
_CONVERTER = re.compile(r"<(?:([A-Za-z_]\w*)(?:\([^<>]*\))?:)?[A-Za-z_]\w*>")
#: A parameter of another syntax (``{id}``, ``:id``, ``[id]``): no converter known.
_OTHER_PARAM = re.compile(r"\{[^/]*\}|:\w+|\[[^/]*\]|\*")


def _converter(segment: str) -> str | None:
    m = _CONVERTER.fullmatch(segment)
    return (m.group(1) or "string") if m else None


def _converters_take(stored: str, asked: str) -> bool:
    """Whether no converter of *stored* (as the sample wrote it) refuses what
    *asked* writes in its place: ``<int:id>`` is not ``<name>``, nor takes
    ``me``. The join's template reads every parameter as one, so this is
    where ``/project/<int:id>`` and ``/project/<name>`` stay two routes."""
    ours, theirs = stored.strip("/").split("/"), asked.strip("/").split("/")
    if len(ours) != len(theirs):
        return True
    for mine, written in zip(ours, theirs, strict=True):
        held, wanted = _converter(mine), _converter(written)
        if held and wanted and held != wanted:
            return False
        literal = wanted is None and not _OTHER_PARAM.fullmatch(written)
        if held in ("int", "float") and literal and not written.replace(".", "", 1).isdigit():
            return False
    return True


def _takes(template: str, concrete: str) -> bool:
    """Whether route path *template* (``/a/{param}``) takes *concrete*."""
    ours, theirs = template.strip("/").split("/"), concrete.strip("/").split("/")
    return len(ours) == len(theirs) and all(
        a == b or (a == "{param}" and b) for a, b in zip(ours, theirs, strict=True)
    )


def _raised_file(group: Mapping[str, Any]) -> str | None:
    return file_of_symbol(group["raised_in"]) if group["raised_in"] else None


def _in_paths(group: Mapping[str, Any], paths: set[str]) -> bool:
    """Whether *group* was raised in a function of one of *paths*: a file by
    its path or its name, a directory (``a/b/``) anywhere under it."""
    f = _raised_file(group)
    if not f:
        return False
    return any(
        f"/{f}".find(f"/{p}") >= 0 if p.endswith("/") else (f == p or f.endswith(f"/{p}"))
        for p in paths
    )


def _in_containers(group: Mapping[str, Any], containers: set[tuple[str, ...]]) -> bool:
    """Whether *group* was raised in a file whose directories and stem hold
    one of *containers* as consecutive parts (``owner`` in
    ``src/.../owner/Pet.java``, ``anitya.lib.versions`` in
    ``anitya/lib/versions/semver.py``)."""
    f = _raised_file(group)
    if not f:
        return False
    parts = [p.lower() for p in f.rsplit(".", 1)[0].split("/")]
    return any(parts[i : i + len(c)] == list(c) for c in containers for i in range(len(parts)))


def _names(group: Mapping[str, Any], names: set[str]) -> bool:
    """Whether one of *names* names the function *group* was raised in or its
    handler, or (a capitalised name, ``AuthService``) the class it was raised
    in: ``auth`` names a function, not a class that happens to share it."""
    raised, handler = group["raised_in"], group["handler"]
    return any(
        (raised and (_name_of(raised, n) or (n[:1].isupper() and _name_of(raised, n, True))))
        or (handler and _name_of(handler, n))
        for n in names
    )


def _name_of(symbol_id: str, name: str, container: bool = False) -> bool:
    """Whether *name* (``login``, ``AuthService.login``, ``service.login``)
    names *symbol_id*: every part it writes is the id's own last parts, the
    file's stem standing before a module-level function. With *container*,
    whether it names the class or file the function is in (``AuthService``)."""
    path, _, qualified = symbol_id.partition("::")
    stem = path.rsplit("/", 1)[-1].split(".", 1)[0]
    held = [p.lower() for p in [stem, *_SEGMENTS.split(qualified)] if p]
    if container:
        # The class a method is in; a module-level function has none (its
        # file stem alone is a module, read by :func:`_in_containers`).
        if len(_SEGMENTS.split(qualified)) < 2:
            return False
        held = held[:-1]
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
    if tool_listed("get_health"):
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
