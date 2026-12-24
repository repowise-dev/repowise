"""Library calls resolved to contracts: the call, the URL it is given, and who gave it.

A stored ``external_call_sites`` row, or a client built at one, says which call
sends a request. :mod:`.values` reads its URL. While the path is a parameter's,
the stored ``calls`` edges are climbed to the callers that write it, so a repo's
own request helper gives one contract at each place it is used.
"""

from __future__ import annotations

import asyncio
import logging
import math
import re
from collections import defaultdict, deque
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from functools import partial
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, NamedTuple, TypeVar

from repowise.core.workspace.origins import EXTRACTION_LAYER_KEY, LAYER_INDEX, ContractOrigin

from ..base import ScanContext
from ..http.client_calls import VERBS
from ..http.dialect import build_consumer_contract
from ..http.java_libraries import JAVA_HTTP_CLIENTS
from ..http.paths import (
    DEFAULT_BASE_KEY,
    HOST_ONLY_KEY,
    extract_path_from_url,
    is_unusable_consumer_path,
    normalize_http_path,
    strip_leading_base_expr,
)
from ..http.python_libraries import PYTHON_HTTP_LIBRARIES, PYTHON_VERB_MODULES
from .budget import OutOfStepsError
from .choices import go_together
from .expressions import Call, Class, Expr, Function, Member, Name, Text, This
from .project import LibrarySite, Project, load_stored_calls
from .templates import (
    UNSETTLED,
    Hole,
    Param,
    Template,
    filled,
    merged,
    starts_with,
    trimmed,
    url_joined,
    written_out,
)
from .values import Client, Frame, Library, Values, in_any_case

if TYPE_CHECKING:
    from repowise.core.workspace.contracts import Contract
    from repowise.core.workspace.repo_index import RepoIndex

_log = logging.getLogger("repowise.workspace.library_calls")
_T = TypeVar("_T")

_PACKAGES = frozenset(
    {lib.module for lib in PYTHON_HTTP_LIBRARIES}
    | {name.rpartition(".")[0] for name in JAVA_HTTP_CLIENTS}
)
#: Functions of a library or a client that take the verb first: ``request("GET", url)``.
_VERB_FIRST = frozenset({"request", "stream", "build_request"})
#: Extraction stat: the stored library references of the files that take too much work to read.
LIBRARY_CALLS_CUT_STAT = "library_calls_cut_short"
#: ``meta`` key: how many callers above the library call the contract sits.
HOPS_KEY = "hops"
_MAX_HOPS = 9
# Requests of one library call that are followed to their callers, the nearest first.
_MAX_CLIMBS = 300
# Values a call's arguments can have together before the request counts as unknown.
_MAX_OPTIONS = 16
# What a library can send a request to: an ``http`` URL, or one that opens with an unknown part.
# A rooted path (a browser's ``/user.png``) or a ``data:`` URL is not one.
_URL_RE = re.compile(r"https?://|\$\{", re.IGNORECASE)
# ``base + "https://x"``, which only the arm for a relative URL would write.
_ABSOLUTE_AFTER_BASE_RE = re.compile(r"[^?]+https?://", re.IGNORECASE)
# ``http://h.com${prefix}/x``: the unknown part is the start of the path, not of the host.
_GLUED_HOST_RE = re.compile(r"https?://[^/${}]*[.:][^/${}]*\w\$\{", re.IGNORECASE)
_QUERY_NAME_RE = re.compile(r"^(q|qs|args|suffix|search|filters?)$|query|param", re.IGNORECASE)
_HOLE_RE = re.compile(r"\$\{([^}]*)\}")
_GLUED_RE = re.compile(r"(?<=[^/])(?:\$\{[^}]*\})+$")
_VERB_MODULE = f"(?:{'|'.join(sorted(PYTHON_VERB_MODULES))})"
# A library function that is not called where it is named, or picked by its verb.
_HELD_RE = re.compile(
    rf"\b{_VERB_MODULE}\.(?:{'|'.join(sorted(VERBS))})\b(?!\s*\()|\bgetattr\(\s*{_VERB_MODULE}\s*,"
)
# ``${url}&page=1``: the unknown part has a query, and a path that is not known either.
_AMPERSAND_RE = re.compile(r"\$\{[^}]*\}&")
# The port after a host that is a hole: ``${host}:${port}/users``, ``${host}:8080/users``.
_HOLE_PORT_RE = re.compile(r"^((?:https?://)?\$\{\w+\}):(?:\$\{\w+\}|\d+)(?=/|\$|$)")


@dataclass(frozen=True)
class ResolvedCall:
    """One library call as one caller reaches it.

    *contract* sits where the path is written, and is None when no path is
    known. *caller_id* is the symbol around that place and *lines* the call
    there. *library_symbol* and *sink* (file, line) are the library call
    itself, *hops* functions further down. *cut_short*: its file takes more
    steps than :data:`.budget.MAX_FILE_STEPS`, so none of its library calls is resolved.
    """

    contract: Contract | None
    library_symbol: str
    sink: tuple[str, int]
    file_path: str
    lines: tuple[int, int]
    caller_id: str | None
    hops: int
    cut_short: bool = False


async def resolve_library_calls(
    repo_alias: str, index: RepoIndex | None, sources: Mapping[str, str]
) -> list[ResolvedCall]:
    """The HTTP calls that the stored graph of *index* and *sources* (path -> text) show.

    Empty for an index without complete library rows: the text readers stand alone there.
    """
    stored = await load_stored_calls(index, _PACKAGES) if index is not None else None
    if index is None or stored is None:
        return []
    resolver = _Resolver(repo_alias, Project(sources, index, stored))
    return await asyncio.to_thread(lambda: list(resolver.resolve()))


def with_resolved_calls(
    contracts: Sequence[Contract], resolved: Collection[ResolvedCall]
) -> list[Contract]:
    """*contracts* with those of *resolved* at the calls no text reader read.

    A text reader's row stays, except where the same call resolved to a longer
    path that ends with the row's: the base it could not read holds the rest.
    """
    added = {_key(c): c for r in resolved if (c := r.contract)}
    at_line: dict[tuple[str, int], list[Contract]] = defaultdict(list)
    for call in resolved:
        if call.contract is not None:
            for line in range(call.lines[0], call.lines[1] + 1):
                at_line[call.file_path, line].append(call.contract)
    kept: list[Contract] = []
    read, completing, kept_whole = set[object](), set[object](), set[object]()
    for row in contracts:
        same = [c for c in at_line.get((row.file_path, row.line or 0), ()) if _same_verb(c, row)]
        if row.role != "consumer" or row.contract_type != "http":
            same = []
        longer = {_key(c) for c in same if _completes(c, row)}
        completing |= longer
        if not longer:
            kept.append(row)
            read |= {_key(c) for c in same}
            kept_whole |= {_key(c) for c in same if c.contract_id == row.contract_id}
    # A line can hold two calls: what completes one row is not a second reading of the other.
    known = (read - completing) | kept_whole
    return [*kept, *(c for key, c in added.items() if key not in known)]


def _key(call: Contract) -> tuple[object, ...]:
    return call.file_path, call.line, call.contract_id, call.meta.get("host")


def _same_verb(a: Contract, b: Contract) -> bool:
    """Whether the two can be one request; calls that share a line may not be."""
    verbs = {c.contract_id.split("::")[1] for c in (a, b)}
    return len(verbs) == 1 or "*" in verbs


def _completes(longer: Contract, row: Contract) -> bool:
    """Whether *longer* is *row*'s request with the path its base holds in front."""
    hosts = {c.meta.get("host") for c in (row, longer)} - {None}
    if len(hosts) > 1:
        return False
    path, whole = (c.contract_id.rpartition("::")[2] for c in (row, longer))
    return whole != path and whole.endswith(path)


class _Sink(NamedTuple):
    """A library call: what it is, its verb and URL, and the base its client adds."""

    symbol: str
    verb: Expr
    url: Expr
    base: Template = ()
    #: Where the base is written.
    base_at: tuple[Expr, Frame] | None = None
    #: The library functions it can be, where it is held in a variable: ``requests.get``.
    verbs: tuple[Template, ...] = ()


class _Request(NamedTuple):
    """A request as read at one place: *call*, written in *fn*. *base* is what its client adds."""

    verb: Template
    base: Template
    path: Template
    fn: Function
    call: Call
    #: The class of the object it is sent through, while the code says which.
    this: Class | None = None
    #: The client joins the two as ``urljoin`` does, so a rooted path replaces the base's own.
    joins: bool = False
    hops: int = 0

    @property
    def method(self) -> str:
        """The verb in upper case, or ``*`` when it is not known."""
        verb = self.verb[0] if len(self.verb) == 1 else None
        return verb.upper() if isinstance(verb, str) and verb.lower() in VERBS else "*"

    @property
    def url(self) -> Template:
        return _on_base(self.base, self.path, joins=self.joins)

    @property
    def params(self) -> list[Param]:
        return [p for p in (*self.verb, *self.base, *self.path) if isinstance(p, Param)]

    def filled(self, given: Mapping[Param, Template]) -> _Request:
        """This request with what is *given* in the place of its parameters."""
        verb, base, path = (filled(t, given) for t in (self.verb, self.base, self.path))
        return self._replace(verb=verb, base=base, path=path)


#: A library call, where it is, and its request at one place that writes it.
_Found = tuple[_Sink, tuple[str, int], _Request]


class _Resolver:
    def __init__(self, repo_alias: str, project: Project) -> None:
        self._alias = repo_alias
        self._project = project
        self._values = Values(project)
        self._budget = project.budget
        #: Calls of a library function that is held in a variable, with their URL and verbs.
        self._handled: dict[Call, tuple[Expr, tuple[Template, ...]]] = {}
        self._holders: set[str] = set()
        #: The files that ran out of steps, with the line it happened at. Nothing of them is
        #: shown, nor of a function that leads to them: the library calls that one line reaches
        #: are read together, to settle verb and slashes.
        self._cut: dict[str, int] = {}

    def resolve(self) -> Iterator[ResolvedCall]:
        """Every request once. One that can carry several verbs has an unknown one."""
        self._read_held_functions()
        requests = list(dict.fromkeys(self._requests()))
        above = self._project.above(self._cut) if self._cut else set()
        whole = [f for f in requests if f[1][0] not in self._cut]
        found = _well_slashed([f for f in whole if self._project.symbol_id(f[2].fn) not in above])
        methods: dict[tuple[Function, Call, str], set[str]] = defaultdict(set)
        for sink, _, request in found:
            if sink.verbs and _is_no_verb(request.verb):
                continue  # a callback that is given the URL too, as `log(url)` is
            methods[request.fn, request.call, _url(request.url)].add(request.method)
        seen: set[tuple[object, ...]] = set()
        for sink, at, request in found:
            method, *others = methods[request.fn, request.call, _url(request.url)] or {"*"}
            made = partial(self._contract, request, sink, "*" if others else method)
            contract = self._or_skip(made, request.fn, request.call.lines[0], None)
            leads = (contract.contract_id, contract.meta.get("host")) if contract else None
            key = (at, request.fn, request.call, leads)
            if key in seen:
                continue
            seen.add(key)
            yield ResolvedCall(
                contract=contract,
                library_symbol=sink.symbol,
                sink=at,
                file_path=request.fn.path,
                lines=request.call.lines,
                caller_id=self._project.symbol_id(request.fn),
                hops=request.hops,
            )
        for path, line in self._cut.items():
            # A cut file that only extends or calls another's client has no reference of its own.
            sites = self._project.stored.sites.get(path) or [LibrarySite(line, "")]
            for site in sites:
                at = site.line, site.line
                yield ResolvedCall(
                    None, site.symbol, (path, site.line), path, at, None, 0, cut_short=True
                )

    def _or_skip(self, read: Callable[[], _T], fn: Function, line: int, other: _T) -> _T:
        """What *read* gives, or *other* when it fails: one odd call costs no other call."""
        try:
            return read()
        except OutOfStepsError:
            if fn.path not in self._cut:
                _log.warning("The library calls of %s take too many steps to read", fn.path)
                self._cut[fn.path] = line
            self._values.forget()
            return other
        except Exception:
            _log.warning("Reading the library call at %s:%d failed", fn.path, line, exc_info=True)
            self._values.forget()
            return other

    def _requests(self) -> Iterator[_Found]:
        """Each library call with where it is, and its request at each place that writes it."""
        for path in sorted(self._files()):
            self._budget.start(path)
            module = self._project.module(path)
            for fn in (module.top, *module.functions) if module is not None else ():
                for call in fn.calls if path not in self._cut else ():
                    at = path, call.lines[0]
                    written = partial(list, self._written(fn, call))
                    for sink, request in self._or_skip(written, fn, call.lines[0], []):
                        yield sink, at, request

    def _files(self) -> set[str]:
        """Files with a library row, and those that share a client of theirs.

        A class shares one by extending theirs, a function by calling one that returns it.
        """
        found: set[str] = set()
        waiting = [*self._project.stored.sites, *self._holders]
        while waiting:
            path = waiting.pop()
            if path not in found:
                found.add(path)
                self._budget.start(path)
                waiting += self._project.stored.heirs.get(path, ())
                module = self._project.module(path)
                for fn in module.functions if module is not None else ():
                    if self._or_skip(partial(self._returns_a_client, fn), fn, fn.start, False):
                        waiting += [caller.path for caller, _ in self._project.callers(fn)]
        return found

    def _returns_a_client(self, fn: Function) -> bool:
        returned = [v for r in fn.returns for v in self._values.read(r.value, Frame(fn, r.line))]
        return any(isinstance(v, Client) for v in returned)

    # -- Library functions held in a variable --------------------------------

    def _read_held_functions(self) -> None:
        """Find the calls of ``send`` in ``send = getattr(requests, verb)`` and ``def f(send, url)``."""
        for path in sorted(p for p, text in self._project.sources.items() if _HELD_RE.search(text)):
            self._budget.start(path)
            module = self._project.module(path)
            for fn in (module.top, *module.functions) if module is not None else ():
                for call in fn.calls:
                    self._or_skip(partial(self._read_held_at, fn, call), fn, call.lines[0], None)

    def _read_held_at(self, fn: Function, call: Call) -> None:
        self._read_held(fn, call)
        for param, taker in self._takers(fn, call):
            for inner in taker.calls:
                if inner.callee == Name(param):
                    self._read_held(taker, inner)

    def _read_held(self, fn: Function, call: Call) -> None:
        """Record *call*, written in *fn*, when its callee is a variable with library functions."""
        called = isinstance(call.callee, Member) and not call.handed
        if called or call in self._handled or self._library_function(fn, call):
            return
        senders = self._values.senders(call.callee, Frame(fn, call.lines[0]))
        if isinstance(call.callee, Member):  # `submit(self.load, ...)` hands over a method
            senders = [s for s in senders if starts_with(s)]
        url = call.keywords.get("url") or (call.args[0] if call.args else None)
        if senders and url is not None:
            self._holders.add(fn.path)
            self._handled[call] = url, tuple(senders)

    def _takers(self, fn: Function, call: Call) -> Iterator[tuple[str, Function]]:
        """The parameters *call* gives a library function, with whose they are."""
        given = [*call.args, *call.keywords.values()]
        if not any(isinstance(x, (Member, Call, Name)) for x in given):
            return
        frame = Frame(fn, call.lines[0])
        for taker in self._project.callees(fn, call):
            for name, value in taker.bind(call).items():
                if isinstance(value, (Member, Call, Name)) and any(
                    starts_with(sender) for sender in self._values.senders(value, frame)
                ):
                    yield name, taker

    # -- Which calls -------------------------------------------------------

    def _sinks(self, fn: Function, call: Call) -> Iterator[_Sink]:
        """*call* as a request, once for each client and base its receiver can have."""
        if call in self._handled:
            url, verbs = self._handled[call]
            yield _Sink("", Text("*"), url, verbs=verbs)
            return
        if fn.path.endswith(".java"):
            yield from self._java_sinks(fn, call)
            return
        verb, url = _verb_and_url(call, self._called(fn, call))
        if verb is None or url is None:
            return
        if (symbol := self._library_function(fn, call)) is not None:
            yield _Sink(symbol, verb, url)
        elif isinstance(call.callee, Member):
            for client in self._values.read(call.callee.of, Frame(fn, call.lines[0])):
                if isinstance(client, Client):
                    yield from self._client_sinks(client, f"{client.dotted}.{call.name}", verb, url)

    def _java_sinks(self, fn: Function, call: Call) -> Iterator[_Sink]:
        """*call* when the index says that it is a client's: Java types the receiver."""
        for site in self._project.stored.sites.get(fn.path, ()):
            owner, _, name = site.symbol.rpartition(".")
            client = JAVA_HTTP_CLIENTS.get(owner)
            on_line = call.lines[0] <= site.line <= call.lines[1]
            if client is None or not on_line or name != call.name:
                continue
            if not self._is_the_call(fn, call, site):
                continue
            verb: Expr | None = None
            if name in client.by_verb:
                verb = call.args[1] if len(call.args) > 1 else None
            elif name in client.methods:
                verb = Text(client.methods[name])
            if verb is not None and call.args:
                # Where the client is made may give it a base for a URL without a host.
                yield _Sink(site.symbol, verb, call.args[0], (Hole("base_url"),))
                return

    def _is_the_call(self, fn: Function, call: Call, site: LibrarySite) -> bool:
        """Whether the row *site* is *call*'s: ``cache.put(k, v); rest.put(url, v);``.

        Of several of that name around its line, the innermost; two alike are told apart by
        nothing that is stored, unless each has a row.
        """
        around = [
            c for c in fn.calls if c.name == call.name and c.lines[0] <= site.line <= c.lines[1]
        ]
        size = min(c.lines[1] - c.lines[0] for c in around)
        alike = [c for c in around if c.lines[1] - c.lines[0] == size]
        rows = sum(s == site for s in self._project.stored.sites[fn.path])
        return call in alike and len(alike) <= rows

    def _client_sinks(self, client: Client, symbol: str, verb: Expr, url: Expr) -> Iterator[_Sink]:
        bases, base = self._bases(client), None
        if client.call is not None and client.frame is not None and len(bases) > 1:
            base = (client.call.keywords["base_url"], client.frame)
        for text in bases:
            yield _Sink(symbol, verb, url, text, base)

    def _called(self, fn: Function, call: Call) -> str:
        """The name *call*'s function has where it is defined: ``from requests import get as fetch``."""
        if isinstance(call.callee, Name) and (found := self._project.taken(fn, call.name)):
            return found[1] or call.name
        return call.name

    def _bases(self, client: Client) -> list[Template]:
        """What *client* puts before a relative URL."""
        if client.call is None or client.frame is None:
            return [(Hole("base_url"),)]
        base = client.call.keywords.get("base_url")
        return self._values.texts(base, client.frame) if base is not None else [()]

    def _library_function(self, fn: Function, call: Call) -> str | None:
        """The stored library function *call* is (``requests.get``), or None.

        Two calls can share a line, so the callee has to read as the row's name too.
        """
        for site in self._project.sites_on(fn.path, call.lines):
            library, _, name = site.symbol.rpartition(".")
            if library in _PACKAGES and name == self._called(fn, call):
                callee = self._values.read(call.callee, Frame(fn, call.lines[0]))
                if Library(site.symbol) in callee:
                    return site.symbol
        return None

    # -- Which URL ---------------------------------------------------------

    def _written(self, fn: Function, call: Call) -> Iterator[tuple[_Sink, _Request]]:
        frame = Frame(fn, call.lines[0])
        for sink in self._sinks(fn, call):
            urls = self._values.texts(sink.url, frame)
            both = [sink.base_at, (sink.url, frame)] if sink.base_at is not None else []
            if both and len(urls) > 1 and go_together(self._project, both):
                urls = [(UNSETTLED,)]
            for verb in sink.verbs or self._values.texts(sink.verb, frame):
                for url in urls:
                    joins = sink.symbol.startswith("aiohttp.")
                    start = _Request(verb, sink.base, url, fn, call, fn.owner, joins)
                    for request in self._climb(start):
                        yield _named(sink, request) if sink.verbs else (sink, request)

    def _climb(self, start: _Request) -> Iterator[_Request]:
        """*start* where its path is written: at its call, or in the callers that pass it.

        The nearest callers come first, and a request met again leads nowhere new.
        """
        waiting, climbed = deque([(start, frozenset({start.call}))]), 0
        seen: set[_Request] = set()
        while waiting:
            self._budget.spend()
            request, passed = waiting.popleft()
            if (known := request._replace(hops=0)) in seen:
                continue
            seen.add(known)
            above = self._above(request, passed)
            if not above:
                yield self._with_fields(request)
            elif (climbed := climbed + 1) > _MAX_CLIMBS:
                continue
            for owner, caller, call in above:
                own = isinstance(call.callee, Member) and isinstance(call.callee.of, This)
                this = caller.owner if own else request.this
                for given in self._given(request, owner, caller, call):
                    up = request.filled(given)._replace(
                        fn=caller, call=call, this=this, hops=request.hops + 1
                    )
                    waiting.append((up, passed | {call}))

    def _above(
        self, request: _Request, passed: frozenset[Call]
    ) -> list[tuple[Function, Function, Call]]:
        """The calls that write what *request* takes from its function; none when it is known here."""
        around = request.fn.around()
        owner = next((p.fn for p in request.params if p.fn in around), None)
        if owner is None or request.hops == _MAX_HOPS:
            return []
        above = [(g, call) for g, call in self._project.callers(owner) if call not in passed]
        # A verb is the caller's to say, and so is what `urljoin` may put in the place of the path.
        asked = [*request.verb, *(p for p in request.params if p.joined)]
        written = _names_a_path(request.url) and not any(isinstance(p, Param) for p in asked)
        if written and not self._passes_a_path(request, owner, above):
            return []
        return [(owner, caller, call) for caller, call in above]

    def _passed(self, param: Param, caller: Function, call: Call) -> list[Template]:
        """What *call*, written in *caller*, gives *param*."""
        given = param.fn.bind(call).get(param.name)
        if param.own:
            on = call.callee.of if isinstance(call.callee, Member) else None
            on = This() if isinstance(on, This) else on  # the same object through `super()`
            given = Member(on, param.name) if on is not None else None
        frame = Frame(caller, call.lines[0])
        if param.called:  # any other function sends no request that is known
            if given is None:
                given, frame = param.fn.params.get(param.name), Frame(param.fn)
            senders = self._values.senders(given, frame) if given is not None else []
            return senders or [(UNSETTLED,)]
        if given is None:
            return self._default(param)
        texts = self._values.texts(given, frame)
        return list(dict.fromkeys(param.given(t) for t in texts))

    def _default(self, param: Param) -> list[Template]:
        default = None if param.own else param.fn.params.get(param.name)
        texts = self._values.texts(default, Frame(param.fn)) if default else [(Hole(param.name),)]
        return list(dict.fromkeys(param.given(t) for t in texts))

    def _given(
        self, request: _Request, owner: Function, caller: Function, call: Call
    ) -> list[dict[Param, Template]]:
        """What *call*, written in *caller*, passes for *request*'s parameters of *owner*."""
        params = [p for p in dict.fromkeys(request.params) if p.fn is owner]
        texts = [self._passed(p, caller, call) for p in params]
        frame, bound = Frame(caller, call.lines[0]), owner.bind(call)
        # A verb goes with every path: a request with several has the method `*`.
        url = {*request.base, *request.path}
        parts = [
            ((bound.get(p.name) or Name(p.name)) if p in url else Text(""), frame) for p in params
        ]
        if math.prod(map(len, texts)) > _MAX_OPTIONS:
            return [dict.fromkeys(request.params, (UNSETTLED,))]
        return [
            dict(zip(params, chosen, strict=True)) for chosen in self._values.together(parts, texts)
        ]

    def _passes_a_path(
        self, request: _Request, owner: Function, above: list[tuple[Function, Call]]
    ) -> bool:
        """Whether most callers fill a parameter after the base with a path of their own.

        ``f"{base}/v4/{path}"`` given ``"projects/1"`` is written in the caller;
        ``f"{base}/users/{user_id}"`` is written here.
        """
        params = {p for p in request.url[1:] if isinstance(p, Param) and p.fn is owner}
        for _ in range(_MAX_HOPS):
            given: dict[Call, list[Template]] = defaultdict(list)
            for p in params:
                for caller, call in above if p.fn is owner else self._project.callers(p.fn):
                    given[call] += self._passed(p, caller, call)
            written = [
                any("/" in starts_with((x,)) for t in ts for x in t) for ts in given.values()
            ]
            if any(written):
                return 2 * sum(written) > len(written)
            params = {p for ts in given.values() for t in ts for p in t if isinstance(p, Param)}
        return False

    def _with_fields(self, request: _Request) -> _Request:
        """*request* with what is left of its parameters filled in.

        A client class keeps its base in a field that its constructor is given.
        The one text every construction passes is that field's; else it is unknown.
        """
        around, given = request.fn.around(), dict[Param, Template]()
        for p in request.params:
            if p.fn not in around:
                given[p] = self._constructed(p, request.this, _MAX_HOPS)
            elif p.unset is not None:
                given[p] = p.unset
            elif p.joined:
                # Whether it keeps the base's own path is only known with its text.
                texts = self._default(p)
                given[p] = texts[0] if len(texts) == 1 and starts_with(texts[0]) else (UNSETTLED,)
        return request.filled(given)

    def _constructed(self, p: Param, this: Class | None, hops: int) -> Template:
        """The one text that every construction of *this* gives *p*, else a hole."""
        texts = {t for g, call in self._constructions(p, this) for t in self._passed(p, g, call)}
        texts = texts or set(self._default(p))
        if hops:
            above = {q for t in texts for q in t if isinstance(q, Param) and q.fn.constructs}
            given = {q: self._constructed(q, this, hops - 1) for q in above}
            texts = {filled(t, given) for t in texts}
        only = texts.pop() if len(texts) == 1 else ()
        written = bool(only) and all(isinstance(x, str) for x in written_out(only))
        return only if written else (Hole(p.name),)

    def _constructions(self, p: Param, this: Class | None) -> list[tuple[Function, Call]]:
        calls = [] if p.own else list(self._project.callers(p.fn))
        # `super().__init__(...)` gives the field to the objects of that class only.
        extending = {
            c for _, c in calls if isinstance(c.callee, Member) and isinstance(c.callee.of, This)
        }
        chosen = [(g, c) for g, c in calls if c in extending and g.owner is this]
        return chosen or [(g, c) for g, c in calls if c not in extending] or calls

    def _contract(self, request: _Request, sink: _Sink, method: str) -> Contract | None:
        url, path = _url(request.url), request.fn.path
        setting, base = _default_base(request.url)
        if UNSETTLED in request.url or (sink.verbs and _is_no_verb(request.verb)):
            return None
        if not _URL_RE.match(url) or re.search(r"\s", url):
            return None
        if _GLUED_HOST_RE.match(url) or _AMPERSAND_RE.match(url):
            return None
        if _ABSOLUTE_AFTER_BASE_RE.match(url) or _adds_an_unknown(url):
            return None
        contract = build_consumer_contract(
            ScanContext(self._alias, path, PurePosixPath(path).suffix, self._project.sources[path]),
            method=method,
            url=url,
            client=_client_name(sink.symbol),
            line=request.call.lines[0],
            origin=ContractOrigin.DATAFLOW,
        )
        if contract is None:
            return None
        meta = {**contract.meta, EXTRACTION_LAYER_KEY: LAYER_INDEX, HOPS_KEY: request.hops}
        if base:
            meta |= {"base_token": setting, DEFAULT_BASE_KEY: base}
        if isinstance(request.url[0], Hole) and request.url[0].host_only:
            meta[HOST_ONLY_KEY] = True
        return replace(contract, meta=meta)


def _client_name(symbol: str) -> str:
    java = JAVA_HTTP_CLIENTS.get(symbol.rpartition(".")[0])
    return java.client if java is not None else symbol.partition(".")[0]


def _verb_and_url(call: Call, name: str) -> tuple[Expr | None, Expr | None]:
    """The arguments of *call* that say what it requests, if *name* is a request function's."""
    at = 1 if name in _VERB_FIRST else 0
    url = call.keywords.get("url") or (call.args[at] if len(call.args) > at else None)
    if at:
        verb = call.keywords.get("method") or (call.args[0] if call.args else Text("*"))
        return in_any_case(verb), url
    return Text(name) if name in VERBS else None, url


def _well_slashed(found: list[_Found]) -> list[_Found]:
    """*found* without the readings of a call that another one differs from in slashes only.

    ``if not path.startswith("/"): path = "/" + path`` leaves ``/apiusers`` or
    ``/api//users`` beside the ``/api/users`` that is sent, whatever way it is written.
    """

    def rank(url: str) -> tuple[bool, int]:
        path = url.partition("?")[0]
        return "//" not in path.partition("://")[2], path.count("/")

    texts = [_url(request.url) for _, _, request in found]
    keys = [
        (request.fn, request.call, request.verb, text.replace("/", ""))
        for (_, _, request), text in zip(found, texts, strict=True)
    ]
    best: dict[tuple[object, ...], str] = {}
    for key, text in zip(keys, texts, strict=True):
        best[key] = max(best.get(key, text), text, key=rank)
    return [f for f, key, text in zip(found, keys, texts, strict=True) if best[key] == text]


def _adds_an_unknown(url: str) -> bool:
    """Whether *url* ends in holes glued to its last segment that are no query: ``/v1${path}``."""
    path, _base = strip_leading_base_expr(extract_path_from_url(url))
    glued = _GLUED_RE.search(path.partition("?")[0].rstrip("/"))
    names = _HOLE_RE.findall(glued.group()) if glued else []
    return not all(_QUERY_NAME_RE.search(name) for name in names)


def _named(sink: _Sink, request: _Request) -> tuple[_Sink, _Request]:
    """*sink* and *request* with the library and the verb of the function that is held."""
    library, _, verb = starts_with(request.verb).partition(".")
    left = merged((verb, *request.verb[1 if library else 0 :]))
    return sink._replace(symbol=f"{library or 'requests'}.request"), request._replace(verb=left)


def _is_no_verb(held: Template) -> bool:
    """Whether *held* is a function that no caller names, or none that sends a request."""
    match held:
        case (str() as verb,):
            return verb.lower() not in VERBS
    return UNSETTLED in held or any(isinstance(p, Param) and p.called for p in held)


def _on_base(base: Template, url: Template, *, joins: bool) -> Template:
    """*url* as a client with *base* sends it: an absolute one ignores the base.

    One that opens with an unknown part counts as absolute when the base is unknown too.
    """
    start = starts_with(url)
    unknown = not start and base and not isinstance(base[0], str)
    if not base or unknown or start.startswith(("http://", "https://")):
        return url
    if joins:
        return url_joined(base, url)
    return (*trimmed(base, "rstrip", ("/",)), "/" + start.lstrip("/"), *(url[1:] if start else url))


def _default_base(url: Template) -> tuple[str, str]:
    """The setting *url* starts with, and the path of the address the code gives it by default."""
    match url:
        case (Hole(name=name, unset=tuple() as unset), *_):
            path = extract_path_from_url(_url(unset))
            return name, normalize_http_path(path) if path.strip("/") else ""
    return "", ""


def _url(template: Template) -> str:
    """*template* as the URL text the shared path rules read, a hole as ``${name}``.

    A setting whose default is only a host stays a hole. It ends before a
    fragment, which is never sent.
    """
    setting, base = _default_base(template)
    if setting and not base:
        template = (Hole(setting), *template[1:])
    elif base and len(template) > 1 and starts_with(template[1:])[:1].isalnum():
        # `url + "users"` with a default of `http://h/v1`: the set value is one that ends in a slash.
        template = (template[0], "/", *template[1:])
    text = "".join(p if isinstance(p, str) else f"${{{p.name}}}" for p in written_out(template))
    return _HOLE_PORT_RE.sub(r"\1", text.partition("#")[0])


def _names_a_path(url: Template) -> bool:
    path, _base = strip_leading_base_expr(extract_path_from_url(_url(url)))
    return not is_unusable_consumer_path(normalize_http_path(path))


__all__ = [
    "LIBRARY_CALLS_CUT_STAT",
    "ResolvedCall",
    "resolve_library_calls",
    "with_resolved_calls",
]
