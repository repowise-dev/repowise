"""Elixir / Phoenix wiring edges.

Elixir modules are reached by NAME, not by file import: a Phoenix router
names its controllers in route macros, an endpoint or router pipes through
plugs by module, a supervision tree lists its children, and a ``defimpl``
binds to its protocol through the dispatch table the compiler builds. The
import graph sees none of it, so a live controller reads as
``in_degree=0`` and dead code flags it.

Same posture as the Rails handler: regex over the source text ingestion
already read, module aliases resolved through a ``defmodule`` index built
from the same pass. File-level ``edge_type="framework"`` edges; the
``unreachable_file`` confidence cap for ``_NAMESPACE_IMPORT_LANGUAGES``
covers the wiring shapes this module does not model.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from ..resolvers import ResolverContext
from .base import (
    DetectionContext,
    FrameworkHandler,
    _add_edge_if_new,
    read_text,
)

if TYPE_CHECKING:
    import networkx as nx

#: Route verbs and router-level macros whose Capitalized argument is a module
#: a route dispatches to. ``forward``/``live``/``socket`` name routers,
#: LiveViews and channels the same way.
_ROUTE_VERB_RE = re.compile(
    r"\b(?:get|post|put|patch|delete|options|head|resources|live|forward|socket)\b"
    r"[^#\n]*?\b([A-Z]\w*(?:\.[A-Z]\w*)*)\b"
)
#: ``plug SomePlug`` / ``plug SomePlug, opts``; a string or atom is a
#: framework plug, not a module of ours.
_PLUG_RE = re.compile(r"\bplug\s+([A-Z]\w*(?:\.[A-Z]\w*)*)\b")
#: A supervision tree's child list: ``children = [...]`` or the ``children:``
#: keyword, either handed to ``Supervisor.start_link`` or returned from
#: ``init/1``. ``[^\]]*`` is enough: a ``{Mod, arg}``` child carries no
#: closing bracket of its own.
_CHILDREN_RE = re.compile(r"\bchildren\s*(?:=|:)\s*\[([^\]]*)\]", re.S)
#: Modules named inside a child list (bare ``Mod`` or ``{Mod, arg}``).
_MODULE_TOKEN_RE = re.compile(r"\b(?:\{)?([A-Z]\w*(?:\.[A-Z]\w*)*)\b")
#: ``defimpl SomeProtocol, for: Type``: the protocol the implementation binds
#: to. The ``for`` type is a data type, not a module file.
_DEFIMPL_RE = re.compile(r"\bdefimpl\s+([A-Z]\w*(?:\.[A-Z]\w*)*)")
#: ``defmodule`` and ``defprotocol`` both bind a module name to a file; a
#: ``defimpl`` names its protocol rather than defining one.
_DEFMODULE_RE = re.compile(
    r"^\s*(?:defmodule|defprotocol)\s+([A-Z]\w*(?:\.[A-Z]\w*)*)", re.M
)

# Tokens that are capitalized but name functions or atoms, not modules, when
# a route line is matched loosely (``get "/", PageController, :home`` has
# none; ``resources "/x", XController, only: [:index]`` only the controller).
_NON_MODULE_TOKENS = frozenset({"only", "except", "as", "param", "name", "do"})


def _elixir_files(parsed_files: dict[str, Any]) -> dict[str, str]:
    """``{path: source}`` for every Elixir file the index read."""
    out: dict[str, str] = {}
    for path, parsed in parsed_files.items():
        if getattr(parsed.file_info, "language", None) != "elixir":
            continue
        text = read_text(parsed)
        if text:
            out[path] = text
    return out


def _module_index(files: dict[str, str]) -> dict[str, str]:
    """``{module name: file}`` from every ``defmodule`` in *files*."""
    index: dict[str, str] = {}
    for path, text in files.items():
        for name in _DEFMODULE_RE.findall(text):
            index.setdefault(name, path)
    return index


def _resolve(token: str, index: dict[str, str], source_path: str) -> str | None:
    """The file a module alias names: exact, else a unique suffix match.

    A router writes ``SomeController`` under ``alias MyAppWeb`` while the
    ``defmodule`` index holds ``MyAppWeb.SomeController``; the suffix match
    bridges the two. An ambiguous suffix resolves to nothing -- the wrong
    file would be worse than none.
    """
    if token in index:
        return index[token]
    suffix = f".{token}"
    hits = {path for name, path in index.items() if name.endswith(suffix)}
    if len(hits) == 1:
        return next(iter(hits))
    # A router's own namespace disambiguates when the token is its sibling.
    own = {
        name
        for name in index
        if index[name] == source_path and name.count(".") >= 1
    }
    for name in own:
        prefix = name.rsplit(".", 1)[0]
        candidate = f"{prefix}.{token}"
        if candidate in index:
            return index[candidate]
    return None


def _add_module_edges(
    graph: nx.DiGraph,
    source_path: str,
    tokens: set[str],
    index: dict[str, str],
) -> int:
    count = 0
    for token in tokens:
        if token in _NON_MODULE_TOKENS:
            continue
        target = _resolve(token, index, source_path)
        if target is not None and _add_edge_if_new(graph, source_path, target):
            count += 1
    return count


def _add_elixir_edges(
    graph: nx.DiGraph,
    parsed_files: dict[str, Any],
    path_set: set[str],
) -> int:
    files = _elixir_files(parsed_files)
    if not files:
        return 0
    index = _module_index(files)
    count = 0

    def children_modules(text: str) -> set[str]:
        modules: set[str] = set()
        for body in _CHILDREN_RE.findall(text):
            modules.update(_MODULE_TOKEN_RE.findall(body))
        return modules

    for path, text in files.items():
        # Routers and endpoints: route verbs, forward/live/socket targets.
        tokens: set[str] = set(_ROUTE_VERB_RE.findall(text))
        # Plugs are wired wherever a pipeline is declared.
        tokens.update(_PLUG_RE.findall(text))
        # A supervision tree's children, in this file's ``children`` lists.
        tokens.update(children_modules(text))
        count += _add_module_edges(graph, path, tokens, index)
        # A ``defimpl`` binds to its protocol: the protocol is used, the
        # implementation is dispatched and never called by name.
        for protocol in _DEFIMPL_RE.findall(text):
            target = _resolve(protocol, index, path)
            if target is not None and _add_edge_if_new(graph, path, target):
                count += 1
    return count


class _ElixirPhoenixHandler:
    def detect(self, dctx: DetectionContext) -> bool:
        return any(p.endswith((".ex", ".exs")) for p in dctx.path_set)

    def add_edges(
        self,
        graph: nx.DiGraph,
        parsed_files: dict[str, Any],
        ctx: ResolverContext,
        path_set: set[str],
    ) -> int:
        return _add_elixir_edges(graph, parsed_files, path_set)


HANDLERS: list[FrameworkHandler] = [_ElixirPhoenixHandler()]
