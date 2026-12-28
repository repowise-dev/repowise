"""Python HTTP consumer dialect: ``requests``, ``httpx`` and Locust's user client.

A Locust task calls the system under test through its user's client
(``self.client.get("/cart")``, ``l.client.post("/cart/empty")``); the path is
relative to the host the run targets, so only a rooted path is kept. Read
only in a file that imports ``locust``, where ``<x>.client`` is that client.
"""

from __future__ import annotations

import ast
import re
from collections import Counter
from collections.abc import Iterator
from dataclasses import replace
from functools import partial
from typing import TYPE_CHECKING

from repowise.core.ingestion.python_local_refs import parse_python_module

from ..langs import PYTHON
from ..strings import PYTHON_SYNTAX, call_arguments, string_constants, url_on_base
from .client_calls import ClientCallMatch, consumer_contracts
from .dialect import METHODS
from .python_libraries import PYTHON_HTTP_LIBRARIES

if TYPE_CHECKING:
    from repowise.core.workspace.contracts import Contract

    from ..base import ScanContext

_CLIENT_MODULES = tuple(lib.module for lib in PYTHON_HTTP_LIBRARIES if lib.module_verbs)
_ALIAS_RE = re.compile(rf"\b(?:{'|'.join(_CLIENT_MODULES)})\s+as\b")
# Match the whole receiver so a longer identifier or an attribute never
# counts just because its last few characters spell a client name.
_REQUESTS_RE = re.compile(rf"(?<![.\w])(\w+)\.({METHODS})\s*\(", re.IGNORECASE)
# `requests.request("PATCH", url)`: the verb is the first argument, the URL the second.
_REQUEST_RE = re.compile(r"(?<![.\w])(\w+)\.request\s*\(")
_VERB_ARG_RE = re.compile(rf"""(["'])({METHODS})\1""", re.IGNORECASE)

# A URL built on a name: `f"{API}/users"`, `API + "/users"`.
_NAMED_BASE_RE = re.compile(r"""[fFrR]{1,2}["']+\{|[A-Za-z_][\w.]*\s*\+""")

_LOCUST_IMPORT_RE = re.compile(r"^[ \t]*(?:from|import)[ \t]+locust\b", re.MULTILINE)
# `self.client.get(` / `l.client.post(`: the verb and the call's opening parenthesis.
_LOCUST_CALL_RE = re.compile(rf"\.client\s*\.\s*({METHODS}|head|options)\s*\(")


def _bindings(tree: ast.Module) -> Iterator[tuple[str, str | None]]:
    """Local name and the module it aliases, or None for a competing binding."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for name in node.names:
                yield name.asname or name.name.partition(".")[0], name.name
        elif isinstance(node, ast.ImportFrom):
            for name in node.names:
                yield name.asname or name.name, None
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            yield node.id, None
        # Exception targets and pattern captures store their names as strings.
        elif isinstance(node, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)) and node.name:
            yield node.name, None
        elif isinstance(node, ast.MatchMapping) and node.rest:
            yield node.rest, None
        elif isinstance(node, ast.arg):
            yield node.arg, None
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            yield node.name, None


def _client_aliases(content: str) -> set[str]:
    """Only trust explicit module aliases with no competing binding in the file."""
    if not _ALIAS_RE.search(content):
        return set()
    tree = parse_python_module(content)
    if tree is None:
        return set()
    aliases: set[str] = set()
    other: set[str] = set()
    for name, module in _bindings(tree):
        if module in _CLIENT_MODULES:
            aliases.add(name)
        else:
            other.add(name)
    return aliases - other


def requests_calls(content: str) -> Iterator[ClientCallMatch]:
    """``requests.<verb>(url, ...)`` and ``requests.request("<verb>", url, ...)``: a
    literal, an f-string or a concatenation as the URL."""
    aliases = _client_aliases(content)
    for m in _REQUESTS_RE.finditer(content):
        if m.group(1).lower() not in _CLIENT_MODULES and m.group(1) not in aliases:
            continue
        args = call_arguments(content, m.end() - 1)
        if args:
            yield ClientCallMatch(
                client="requests", url=args[0], offset=m.start(), method=m.group(2).upper()
            )
    for m in _REQUEST_RE.finditer(content):
        if m.group(1).lower() not in _CLIENT_MODULES and m.group(1) not in aliases:
            continue
        args = call_arguments(content, m.end() - 1)
        verb = _VERB_ARG_RE.fullmatch(args[0].strip()) if args and len(args) > 1 else None
        if verb is not None:
            yield ClientCallMatch(
                client="requests", url=args[1], offset=m.start(), method=verb.group(2).upper()
            )


def locust_calls(content: str) -> Iterator[ClientCallMatch]:
    """``<user>.client.<verb>(path, ...)`` in a locustfile; the path is the first argument."""
    if _LOCUST_IMPORT_RE.search(content) is None:
        return
    for m in _LOCUST_CALL_RE.finditer(content):
        args = call_arguments(content, m.end() - 1)
        if args:
            yield ClientCallMatch(
                client="locust", url=args[0], offset=m.start(), method=m.group(1).upper()
            )


def _once_bound(ctx: ScanContext) -> dict[str, str]:
    """The file's string constants whose name nothing else in it binds, a parameter included."""
    constants = string_constants(ctx.content, PYTHON_SYNTAX, ctx._mask(strings=True))
    tree = parse_python_module(ctx.content) if constants else None
    if tree is None:
        return {}
    bound = Counter(name for name, _ in _bindings(tree))
    return {name: rhs for name, rhs in constants.items() if bound[name] <= 1}


class PythonClientsDialect:
    name = "python-clients"
    extensions = PYTHON
    requires = (
        *(s for m in _CLIENT_MODULES for s in (m, m.capitalize(), m.upper())),
        "locust",
    )

    def extract(self, ctx: ScanContext) -> list[Contract]:
        content = ctx.content
        calls = list(requests_calls(content))
        if any(_NAMED_BASE_RE.match(c.url) for c in calls):
            compose = partial(
                url_on_base, syntax=PYTHON_SYNTAX, constants=_once_bound(ctx), content=content
            )
            calls = [replace(c, compose=compose) for c in calls]
        out = consumer_contracts(ctx, calls, PYTHON_SYNTAX)
        if "locust" in content:
            out += consumer_contracts(ctx, locust_calls(content), PYTHON_SYNTAX, rooted_only=True)
        return out
