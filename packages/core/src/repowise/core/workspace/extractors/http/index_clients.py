"""HTTP consumer contracts at the call sites of *confirmed* wrapper functions.

The regex dialect (:mod:`.js_clients`) recognises a client call by the callee's
name. This module recognises one by asking :mod:`.wrappers` whether the callee
actually reaches an HTTP sink, so a function named ``fetchUser`` that only reads
a cache yields nothing, and a wrapper whose name carries no HTTP word is still
found.

It also parses the call's argument list properly rather than matching a literal
that happens to sit next to a parenthesis. That difference is what recovers the
bulk of the missing recall: the frontend spells every call
``this.fetch<SnapshotResponse>(`/snapshots/${id}`)``, and the existing dialect's
``fetch\\s*\\(`` cannot match across the ``<SnapshotResponse>`` type argument.

Python reaches its endpoints a second way no wrapper confirmation can see: the
call goes through a *variable* bound to a client instance
(``async with httpx.AsyncClient() as http`` … ``http.post(url)``), so its
receiver is neither absent nor ``self``. Those bindings come from
:func:`.wrappers.bound_clients` and count as sink calls in their own right.
Measured on a FastAPI service that calls its frontend: 42 such calls against 3
with a literal ``httpx.``/``requests.`` receiver, the only shape the text
dialect matches.

Unresolved paths are counted, never guessed and never silently dropped — see
:func:`extract_consumers`' ``unresolved`` return value.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from repowise.core.workspace.origins import EXTRACTION_LAYER_KEY, LAYER_INDEX, ContractOrigin

from ..base import line_at
from ..calls import FileStrings
from ..langs import PYTHON
from ..strings import (
    JS_SYNTAX,
    NAME_RE,
    PYTHON_SYNTAX,
    match_paren,
    split_first_arg,
    split_top_level,
)
from .client_calls import VERBS, is_rooted_url, join_base, method_from_options
from .dialect import build_consumer_contract
from .js_clients import based_url, wrapper_prefixes
from .js_methods import argument_methods, fetch_methods, verb_of_name
from .node_clients import FieldScope
from .thin_wrappers import ThinCalls, imported_constants, thin_wrapper_calls
from .wrappers import (
    DEFAULT_HOP_BUDGET,
    GENERIC_ARGS,
    BoundClient,
    bound_clients,
    confirm_wrappers,
    imports_client_library,
    mask_source,
    sink_call_names,
    sink_patterns,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from repowise.core.workspace.contracts import Contract
    from repowise.core.workspace.repo_index import IndexedSymbol

    from ..base import ScanContext

# A call to a named function, optionally through ``this``/``self`` and optionally
# carrying TypeScript type arguments. The name is captured to be looked up
# against the confirmed-wrapper set; it is never pattern-matched for meaning.
_CALL_RE = re.compile(
    r"(?<![.\w$])(?:(?P<recv>this|self)\s*\.\s*)?(?P<name>[A-Za-z_$][\w$]*)\s*"
    + GENERIC_ARGS
    + r"\(",
)

# A method call through an instance receiver. Kept apart from ``_CALL_RE``
# rather than folded into it: widening that shared pattern would change what
# the JS/TS pass sees in every file.
_CLIENT_CALL_RE = re.compile(
    r"(?<![.\w])(?:self\s*\.\s*)?(?P<recv>[A-Za-z_]\w*)\s*\.\s*(?P<verb>\w+)\s*\(",
)

# ``request`` is absent on purpose: it takes the method as its first argument
# and the URL as its second, so this rule would record the verb as the path.
_HTTP_VERBS = VERBS

# Module-level names so a test can stand in a failing scanner.
_match_paren = match_paren
_split_first_arg = split_first_arg


def _first_arg_url(arg: str, strings: FileStrings) -> str | None:
    """The URL a call's first argument names, or ``None`` if it is not one.

    The argument must resolve through the file's string syntax: a literal, an
    f-string or template, a concatenation, or a name the file binds once to
    one of those. A name it does not bind returns ``None``, because that is
    not a path this layer may claim to know. The result then faces the same
    concreteness test in every language.
    """
    url = strings.text(arg)
    return url if url is not None and is_rooted_url(url) else None


# ``os.environ.get("USERS_URL")``, ``os.getenv("USERS_URL")``, ``os.environ["USERS_URL"]``.
_ENV_NAME_RE = re.compile(r"""(?:environ\.get|getenv|environ)\s*[(\[]\s*['"](\w+)['"]""")


def _bound_client(clients: list[BoundClient], receiver: str, line: int) -> BoundClient | None:
    """The client instance *receiver* is bound to at *line*, or ``None``."""
    for client in clients:
        if client.var == receiver and client.start <= line <= client.end:
            return client
    return None


def _base_text(expr: str, strings: FileStrings) -> str:
    """The base a client's ``base_url=`` names, or a ``${NAME}`` token standing for it.

    A base read from the environment or a name the file does not bind is kept
    as a token, as the JS reader keeps one, so a call is not dropped for its
    host being unknown.
    """
    text = strings.text(expr)
    if text is not None:
        return text
    env = _ENV_NAME_RE.search(expr)
    if env:
        return "${" + env.group(1) + "}"
    name = NAME_RE.match(expr)
    return "${" + (name.group(0) if name else "base") + "}"


def _instance_url(first: str, client: BoundClient, strings: FileStrings) -> str | None:
    """The URL a call through *client* reaches: its first argument, joined onto its base."""
    if not client.base:
        return _first_arg_url(first, strings)
    path = strings.text(first)
    if path is None:
        return None
    url = join_base(_base_text(client.base, strings), path)
    return url if is_rooted_url(url) else None


def _declaration_sites(symbols: Sequence[IndexedSymbol]) -> set[tuple[int, str]]:
    """``(line, name)`` for each callable's own declaration.

    A method declaration is syntactically a call — ``fetch<T>(path: string)`` —
    so without this the wrapper's own signature would be read as a call site
    with an unresolvable first argument, inflating the unresolved count with
    one phantom per wrapper.
    """
    return {
        (s.start_line, s.name) for s in symbols if s.kind in {"function", "method", "constructor"}
    }


def _confirmed_ranges(
    symbols: Sequence[IndexedSymbol], confirmed: set[str]
) -> list[tuple[int, int]]:
    """Line extents of the symbols confirmed to reach a sink."""
    return [
        (s.start_line, s.end_line)
        for s in symbols
        if s.name in confirmed and s.kind in {"function", "method", "constructor"}
    ]


def _within(ranges: list[tuple[int, int]], line: int) -> bool:
    return any(start <= line <= end for start, end in ranges)


def extract_consumers(
    ctx: ScanContext,
    symbols: Sequence[IndexedSymbol],
    budget: int = DEFAULT_HOP_BUDGET,
) -> tuple[list[Contract], int]:
    """Consumer contracts at confirmed wrapper call sites, plus an unresolved count.

    The second element counts call sites of a wrapper *known to take a URL path*
    — proven by another call site in the same file passing it a concrete literal
    — whose own path argument could not be resolved statically, plus every
    unresolved call through a bound client instance (whose binding already
    proves the first argument is a URL, so no such gate applies). Those are real
    endpoint calls this layer cannot name; reporting the number is what keeps
    the recall figure honest rather than flattering.

    A call whose verb is not settled is noted on *ctx* instead: the text readers may meet it too.
    """
    is_python = ctx.suffix in PYTHON
    thin = ThinCalls() if is_python else ctx.once(thin_wrapper_calls)
    # No sink anywhere in the raw text means no wrapper can be confirmed and no
    # receiverless sink call can exist, so the two O(n) masking passes below
    # would run to find nothing. Masking only removes matches, so a miss here is
    # a miss there. Most files in a repo take this exit.
    if not (
        any(p.search(ctx.content) for p in sink_patterns(ctx.suffix))
        or imports_client_library(ctx.content, ctx.suffix)
    ):
        return [], len(thin.unread)

    confirmed = confirm_wrappers(symbols, ctx.content, ctx.suffix, budget)
    sinks = sink_call_names(ctx.suffix)

    # Comments are blanked (string bodies are not — the URL literal is what we
    # are here to read). This both stops a commented-out call becoming a
    # contract and keeps an apostrophe in prose from desynchronising the
    # argument scanner. Masking preserves offsets and length, so slices taken
    # against this text are the real argument text.
    content = mask_source(ctx.content, ctx.suffix)
    # A second mask for Python, with string bodies blanked too. Offsets are
    # preserved, so this locates code positions while the text above supplies
    # their bytes. Everything Python-side is found through it, because a log
    # line reading ``"call foo.get('/api/x') to see"`` is prose, not a call, and
    # reading it off ``content`` would mint a contract for an unmade request.
    code = mask_source(ctx.content, ctx.suffix, strings=True) if is_python else ""
    clients = bound_clients(code, ctx.suffix, symbols, source=content)
    if not confirmed and not sinks and not clients:
        return [], len(thin.unread)

    if is_python:
        strings = FileStrings(content, PYTHON_SYNTAX, code or None)
    else:
        strings = FileStrings(content, JS_SYNTAX, settled=imported_constants(ctx))
    declarations = _declaration_sites(symbols)
    fields = None if is_python else FieldScope(strings)
    prefixes = wrapper_prefixes(content, confirmed, strings, fields) if fields else {}

    # Pass 1: every call site of a confirmed wrapper, split into resolved
    # (concrete literal) and unresolved. The set of wrappers proven to take a
    # path is only complete once the whole file has been scanned, so the
    # unresolved tally is settled afterwards.
    resolved: list[tuple[str, str, str, int, ContractOrigin, int]] = []  # + origin, offset
    unresolved_by_callee: dict[str, int] = {}
    path_taking: set[str] = set()
    # Calls whose argument list would not parse. Kept apart from the
    # non-literal tally because they must be reported unconditionally: the
    # `path_taking` gate below is a judgement about what a *resolved* call
    # proved, and a call that never parsed proved nothing either way. Gating
    # these would let a scanner failure zero itself out.
    parse_failures = 0
    thin_unread = len(thin.unread)
    confirmed_ranges = _confirmed_ranges(symbols, confirmed)

    for m in _CALL_RE.finditer(content):
        name = m.group("name")
        # Either the callee is a wrapper proven to reach a sink, or the call is
        # a receiverless call to a sink itself (a streaming endpoint calls the
        # global ``fetch`` directly, bypassing the client's own wrapper). A
        # *member* call that merely shares a sink's name — ``this.fetch(...)`` —
        # gets no such shortcut and must be confirmed on its own merits.
        is_sink_call = m.group("recv") is None and name in sinks
        if not is_sink_call and name not in confirmed:
            continue
        line = line_at(content, m.start())
        if (line, name) in declarations:
            continue  # the wrapper's own signature, not a call to it
        if m.start() in thin.requests:  # read with the wrapper's own base and method
            path_taking.add(name)
            resolved += [
                (name, url, method, line, ContractOrigin.TYPED_CLIENT, m.start())
                for method, url in thin.requests[m.start()]
            ]
            continue
        if m.start() in thin.answered:
            continue
        open_idx = m.end() - 1
        close_idx = _match_paren(content, open_idx)
        if close_idx < 0:
            # A call whose argument list would not parse is still a call to a
            # wrapper. Counting it rather than dropping it keeps the guarantee
            # that nothing located is silently discarded — a scanner failure
            # must show up in the number, not hide inside it.
            parse_failures += 1
            continue
        first, rest = _split_first_arg(content[open_idx + 1 : close_idx])
        if fields is not None and "this." in first:
            fields.enter(m.start())
        url = _first_arg_url(first, strings)
        if fields is not None:
            # The base a class field or the wrapper's own body adds; one that
            # does not resolve leaves the call unresolved, not matched bare.
            url = based_url(url, "" if is_sink_call else prefixes.get(name, ""), fields)
        if url is None:
            # The wrapper's own plumbing — ``fetch(path)`` inside the very
            # function that wraps it — is not a lost endpoint. Whatever flows
            # through it is already counted at that wrapper's call sites, so
            # counting it here would report each indirection as a miss.
            if is_sink_call and _within(confirmed_ranges, line):
                continue
            unresolved_by_callee[name] = unresolved_by_callee.get(name, 0) + 1
            continue
        path_taking.add(name)
        after_url = [a.strip() for a in split_top_level(rest, ",")]
        if is_python:
            methods = [method_from_options(after_url)]
        elif is_sink_call:
            methods = fetch_methods(content, m.start())
        else:
            methods = argument_methods(content, after_url, m.start(), name)
        if "" in methods:
            ctx.note_unread_verb(m.start("name"))  # where the text readers note it
            continue
        default = (not is_python and verb_of_name(name)) or "GET"
        for method in methods:
            resolved.append(
                (name, url, method or default, line, ContractOrigin.TYPED_CLIENT, m.start())
            )

    # Pass 1b: calls through a variable bound to an HTTP client instance. No
    # wrapper confirmation applies — the binding already proves the receiver.
    client_unresolved = 0
    for m in _CLIENT_CALL_RE.finditer(code) if clients else ():
        verb = m.group("verb")
        if verb not in _HTTP_VERBS:
            continue
        line = line_at(content, m.start())
        client = _bound_client(clients, m.group("recv"), line)
        if client is None:
            continue
        open_idx = m.end() - 1
        close_idx = _match_paren(content, open_idx)
        if close_idx < 0:
            parse_failures += 1
            continue
        first, _ = _split_first_arg(content[open_idx + 1 : close_idx])
        url = _instance_url(first, client, strings)
        if url is None:
            # Unconditional, unlike the wrapper tally above: a client's
            # ``.post`` takes a URL by definition, so ``path_taking`` has no
            # ambiguity to resolve and every miss here is a real endpoint call.
            client_unresolved += 1
            continue
        origin = ContractOrigin.INSTANCE_BASE if client.base else ContractOrigin.TYPED_CLIENT
        resolved.append((client.library, url, verb.upper(), line, origin, m.start()))


    out: list[Contract] = []
    for callee, url, method, line, origin, offset in resolved:
        # Higher than the regex dialect's 0.65/0.75: the callee is a confirmed
        # sink-reaching wrapper and the URL is a whole literal argument, not a
        # string that happened to sit next to a parenthesis.
        contract = build_consumer_contract(
            ctx, method=method, url=url, client=callee, line=line, origin=origin, offset=offset
        )
        if contract is not None:
            contract.meta[EXTRACTION_LAYER_KEY] = LAYER_INDEX
            out.append(contract)

    # Only a wrapper some call site proved takes a URL contributes unresolved
    # counts. Without that gate every ``client.getSnapshot(id)`` — a call to an
    # API method, whose first argument is an id and never was a path — would be
    # reported as an unresolved endpoint, and the number would mean nothing.
    unresolved = sum(n for name, n in unresolved_by_callee.items() if name in path_taking)
    return out, unresolved + parse_failures + client_unresolved + thin_unread
