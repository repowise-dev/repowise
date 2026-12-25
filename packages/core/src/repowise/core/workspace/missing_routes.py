"""Which unmatched HTTP calls may be said to have no route.

Most calls that match nothing are fine: the program they reach is outside the
workspace, or its routes are written in a form extraction does not read. So a
call is named only when every fact here holds, and stays unmatched otherwise:

1. its reason is ``no_provider`` and its client was not guessed from a name;
2. every segment of its path was read, and it asks for no file;
3. calls beside it with the same base reach one repo, which places this one;
4. every route found in that repo was read;
5. that repo serves other routes in the same area;
6. no repo has a route it might be, whatever the method.

:mod:`.missing_route_evidence` adds the last one, which needs the source: the
path's last word is written nowhere in that repo's code. This module does no I/O.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace

from repowise.core.workspace.contracts import Contract, ContractLink, normalize_contract_id
from repowise.core.workspace.diagnostics import (
    ExtractionDiagnostics,
    UnmatchedConsumer,
    UnmatchedReason,
)
from repowise.core.workspace.extractors.http.dialect import open_route_head
from repowise.core.workspace.extractors.http.paths import (
    MOUNT_PREFIX_SEGMENTS,
    VERSION_SEGMENT_RE,
    candidate_http_path,
)
from repowise.core.workspace.origins import ContractOrigin

#: Linked neighbours that place a call, and the share of the neighbours they must be.
_MIN_NEIGHBOURS = 3
_MIN_NEIGHBOUR_SHARE = 0.8
#: Routes the repo serves in the call's area before a gap there says something.
_MIN_AREA_ROUTES = 2

_PARAM = "{param}"
_READ_SEGMENT_RE = re.compile(r"\{param\}|[a-z0-9][a-z0-9_.\-]*")
_FILE_ENDING_RE = re.compile(r"\.[a-z][a-z0-9]{1,11}$")

_Key = tuple[str, str, str]


@dataclass
class Suspect:
    """An unmatched call that every stored fact says *repo* should serve and does not."""

    row: UnmatchedConsumer
    call: Contract
    repo: str
    #: The last word of the path, which the repo's code must not write.
    word: str
    #: Files of *repo* that call routes, when it calls itself: they write the word too.
    callers: set[str] = field(default_factory=set)
    #: Routes that end in a parameter just above the call, which their source may
    #: open to every path below them.
    above: list[Contract] = field(default_factory=list)


def find_suspects(
    contracts: list[Contract], links: list[ContractLink], diagnostics: ExtractionDiagnostics
) -> list[Suspect]:
    """The unmatched calls that hold the first six facts of this module."""
    calls = [c for c in contracts if c.contract_type == "http" and c.role == "consumer"]
    first = _by_row(calls)
    neighbours = _Neighbours(calls, links, diagnostics)
    routes = _Routes([c for c in contracts if c.contract_type == "http" and c.role == "provider"])
    asked = [
        (row, first.get(_key(row.repo, row.file_path, row.contract_id)))
        for row in diagnostics.unmatched_consumers
        if row.contract_type == "http" and row.reason == UnmatchedReason.NO_PROVIDER
    ]
    suspects = []
    for row, call in asked:
        repo = _repo_without_route(call, neighbours, routes) if call else None
        if repo is None or diagnostics.http_routes_unresolved.get(repo):
            continue
        path = _segments(call.contract_id)
        suspects.append(
            Suspect(
                row=row,
                call=call,
                repo=repo,
                word=[s for s in path if s != _PARAM][-1],
                callers={c.file_path for c in calls if c.repo == repo}
                if repo == call.repo
                else set(),
                above=routes.above(path),
            )
        )
    return suspects


def _by_row(calls: list[Contract]) -> dict[_Key, Contract]:
    """The call each unmatched row stands for: the first one its file makes."""
    first: dict[_Key, Contract] = {}
    for c in calls:
        if not c.meta.get("external"):
            key = _key(c.repo, c.file_path, c.contract_id)
            kept = first.setdefault(key, c)
            if kept.symbol_id != c.symbol_id:  # two functions make it, so neither speaks for it
                first[key] = replace(kept, symbol_id=None)
    return first


def _repo_without_route(call: Contract, neighbours: _Neighbours, routes: _Routes) -> str | None:
    """The repo that should serve *call* and has no route it might be, if one is known."""
    path = _segments(call.contract_id)
    if call.origin == ContractOrigin.NAME_HEURISTIC or not _fully_read(path):
        return None
    repo = neighbours.reached_by(call)
    if repo is None or routes.in_area(repo, path) < _MIN_AREA_ROUTES or routes.may_serve(path):
        return None
    return repo


class _Neighbours:
    """Which repo the calls that share a call's base reach."""

    def __init__(
        self, calls: list[Contract], links: list[ContractLink], diagnostics: ExtractionDiagnostics
    ) -> None:
        reached: dict[_Key, set[str]] = defaultdict(set)
        for lk in links:
            if lk.contract_type == "http":
                consumer_id = lk.consumer_contract_id or lk.contract_id
                reached[_key(lk.consumer_repo, lk.consumer_file, consumer_id)].add(lk.provider_repo)
        for u in diagnostics.in_service_consumers:
            if u.contract_type == "http":
                reached.setdefault(_key(u.repo, u.file_path, u.contract_id), {u.repo})
        self._totals: Counter[tuple] = Counter()
        self._repos: dict[tuple, Counter[str]] = defaultdict(Counter)
        for c in calls:
            if c.meta.get("external"):
                continue
            for scope in _scopes(c):
                self._totals[scope] += 1
                self._repos[scope].update(reached.get(_key(c.repo, c.file_path, c.contract_id), ()))

    def reached_by(self, call: Contract) -> str | None:
        """The repo *call*'s neighbours reach, those of its file before those of its client."""
        for scope in _scopes(call):
            others = self._totals[scope] - 1
            if others < _MIN_NEIGHBOURS:
                continue
            repo, linked = next(iter(self._repos[scope].most_common(1)), (None, 0))
            if linked >= _MIN_NEIGHBOURS and linked / others >= _MIN_NEIGHBOUR_SHARE:
                return repo
        return None


def _scopes(call: Contract) -> tuple[tuple, tuple]:
    base = tuple(call.meta.get(k) for k in ("base_token", "host", "host_prefix"))
    return (
        ("file", call.repo, call.file_path, base),
        ("client", call.repo, call.meta.get("client"), base),
    )


class _Routes:
    """The routes every repo serves, asked loosely: a doubt counts as a route."""

    def __init__(self, providers: list[Contract]) -> None:
        self._paths: set[tuple[str, ...]] = set()
        self._open: set[tuple[str, ...]] = set()
        for p in providers:
            self._paths.add(tuple(_segments(p.contract_id)))
            if (head := open_route_head(p)) is not None:
                self._open.add(tuple(head))
        self._ending_in_param = [p for p in providers if _segments(p.contract_id)[-1:] == [_PARAM]]
        self._areas = Counter((p.repo, _area(_segments(p.contract_id))) for p in providers)

    def in_area(self, repo: str, path: list[str]) -> int:
        """How many routes *repo* serves under *path*'s first word."""
        return self._areas[(repo, _area(path))]

    def above(self, path: list[str]) -> list[Contract]:
        """The routes *path* would reach if their last parameter took more than one segment."""
        return [p for p in self._ending_in_param if _is_below(path, _segments(p.contract_id)[:-1])]

    def may_serve(self, path: list[str]) -> bool:
        """Whether any repo has a route that *path* might reach."""
        return any(_may_be(path, list(route)) for route in self._paths) or any(
            _is_below(path, list(head)) for head in self._open
        )


def _may_be(call: list[str], route: list[str]) -> bool:
    call_core, route_core = _core(call), _core(route)
    for a, b in ((call, route), (call_core, route_core)):
        if len(a) == len(b) and _words(route) and _overlaps(a, b):
            return True
        # An open last segment may stand for the rest of a longer route.
        if a and a[-1] == _PARAM and len(b) >= len(a) and _overlaps(a[:-1], b[: len(a) - 1]):
            return True
    # A mount prefix one side leaves out: one path ends with the other.
    if len(route) > len(call):
        return _same_tail(call, route)
    if route[:1] == [_PARAM]:  # its mount may be one extraction could not read
        return _overlaps(route, _tail(call, route))
    return _same_tail(route, call)


def _is_below(call: list[str], head: list[str]) -> bool:
    """Whether a route open below *head* takes *call*, a mount prefix aside."""
    if any(
        len(a) >= len(b) and _overlaps(a[: len(b)], b)
        for a, b in ((call, head), (_core(call), _core(head)))
    ):
        return True
    # A prefix only the call has, then one only the route has.
    return any(_same_start(head, call[i:]) for i in range(1, len(call))) or any(
        _same_start(head[i:], call) for i in range(1, len(head))
    )


def _overlaps(a: list[str], b: list[str]) -> bool:
    """Whether two paths of one length agree, a ``{param}`` on either side fitting any word."""
    return all(x == y or _PARAM in (x, y) for x, y in zip(a, b, strict=True))


def _tail(path: list[str], short: list[str]) -> list[str]:
    return path[len(path) - len(short) :]


def _same_tail(short: list[str], long: list[str]) -> bool:
    """Whether *long* ends as *short* does. They must share a word there, or any
    path of parameters would do."""
    return _same_start(short, _tail(long, short))


def _same_start(short: list[str], long: list[str]) -> bool:
    start = long[: len(short)]
    return (
        len(start) == len(short)
        and _overlaps(short, start)
        and any(a == b != _PARAM for a, b in zip(short, start, strict=True))
    )


def _key(repo: str, file_path: str, contract_id: str) -> _Key:
    return repo, file_path, normalize_contract_id(contract_id)


def _segments(contract_id: str) -> list[str]:
    return [s for s in normalize_contract_id(contract_id).split("::", 2)[2].split("/") if s]


def _core(path: list[str]) -> list[str]:
    return [s for s in candidate_http_path("/".join(path)).split("/") if s]


def _area(path: list[str]) -> str | None:
    return next(iter(_core(path)), None)


def _words(path: list[str]) -> list[str]:
    """The segments that name something: no parameter, mount or version."""
    return [
        s
        for s in path
        if s != _PARAM and s not in MOUNT_PREFIX_SEGMENTS and not VERSION_SEGMENT_RE.match(s)
    ]


def _fully_read(path: list[str]) -> bool:
    return (
        bool(_words(path))
        and all(_READ_SEGMENT_RE.fullmatch(s) for s in path)
        and not _FILE_ENDING_RE.search(path[-1])
    )
