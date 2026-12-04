"""Elixir wiring that names a module and imports nothing.

An Elixir module is reached by NAME. ``alias`` / ``import`` / ``use`` /
``require`` resolve to file edges already (``resolvers/elixir.py``); what they
never see is the wiring the runtime and macros do from a module name written in
a call argument:

* a Phoenix router's route macros (``get "/", PageController, :index``,
  ``live``, ``resources``, ``forward``), read through the ``scope "/", App do``
  alias blocks that prefix the names inside them, and an endpoint's ``socket``
  and a socket's ``channel``;
* ``plug SomePlug`` and ``action_fallback SomeController``;
* a supervision tree's child list (``children = [Repo, {Worker, arg}]``);
* ``defimpl Protocol, for: Type``, dispatched through the protocol and named
  by no one;
* ``mix.exs`` (``mod: {App.Application, []}``) and ``config/*.exs``
  (``config :app, App.Endpoint, ...``), which a Mix task evaluates.

Modules resolve through the declared-module index the import resolver builds,
so ``defmodule`` is read once. File-level ``edge_type="framework"`` edges,
like the Rails handler's. Every pattern is anchored to the start of a line, or
to the construct that carries the name, so ``Map.get(map, Key)`` and
``Repo.delete(User)`` are not routes.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from ..resolvers.elixir import module_index
from ..resolvers.module_name_index import lookup_module
from .base import DetectionContext, FrameworkHandler, _add_edge_if_new, read_text_from

if TYPE_CHECKING:
    import networkx as nx

    from ..resolvers import ResolverContext

_ALIAS = r"[A-Z]\w*(?:\.[A-Z]\w*)*"
_ALIAS_RE = re.compile(rf"\b{_ALIAS}\b")

#: A whole-line comment. An end-of-line one is left in place: a module named
#: there resolves to a real file, which is a mention and harmless.
_COMMENT_LINE_RE = re.compile(r"^[ \t]*#.*$", re.M)

#: Route and socket macros whose second argument is the module they dispatch
#: to: ``get "/x", Ctrl, :act``, ``match :*, "/x", Ctrl, :act``,
#: ``live "/x", FooLive``, ``forward "/x", Router``, ``channel "t:*", Chan``.
_ROUTE_RE = re.compile(
    r"^[ \t]*"
    r"(?:get|post|put|patch|delete|options|head|match|resources|live|forward|socket|channel)"
    r'[ \t]+(?::[\w*]+[ \t]*,[ \t]*)?"[^"\n]*"[ \t]*,[ \t]*'
    rf"(?P<module>{_ALIAS})"
)
#: ``scope "/api", MyAppWeb.Api do``: the alias prefixes the names inside it.
_SCOPE_RE = re.compile(
    rf'^[ \t]*scope[ \t]+"[^"\n]*"[ \t]*,[ \t]*(?P<module>{_ALIAS})\b[^\n]*\bdo[ \t]*$'
)
#: ``plug Mod`` / ``plug Mod, opts`` / ``action_fallback Mod``. ``plug :atom``
#: and ``plug "x"`` name no module.
_PLUG_RE = re.compile(rf"^[ \t]*(?:plug|action_fallback)[ \t(]+(?P<module>{_ALIAS})", re.M)
#: The opening of a supervision tree's child list.
_CHILDREN_RE = re.compile(
    r"\bchildren\b[ \t]*(?:=|:)[ \t]*\[|\b(?:start_link|init)[ \t]*\([ \t]*\["
)
#: ``defimpl Proto, for: Type`` or ``for: [A, B]``.
_DEFIMPL_RE = re.compile(
    rf"^[ \t]*defimpl[ \t]+(?P<protocol>{_ALIAS})[ \t]*,[ \t]*for:[ \t]*(?P<types>\[[^\]]*\]|{_ALIAS})",
    re.M,
)
#: ``alias A.B.C``, ``alias A.B.C, as: D`` and ``alias A.B.{C, D.E}``.
_ALIAS_STMT_RE = re.compile(
    rf"^[ \t]*alias[ \t]+(?P<module>{_ALIAS})"
    r"(?:\.\{(?P<group>[^}]*)\}|[ \t]*,[ \t]*as:[ \t]*(?P<as>[A-Z]\w*))?",
    re.M,
)


def _aliases(text: str) -> dict[str, str]:
    """``{short name: full module}`` from the ``alias`` statements in *text*.

    The short name is the alias's last segment, Elixir's own rule; a module
    alias, not a type, so ``type_names`` has no say here.
    """
    out: dict[str, str] = {}
    for stmt in _ALIAS_STMT_RE.finditer(text):
        module = stmt["module"]
        if stmt["group"] is not None:
            for part in (p.strip() for p in stmt["group"].split(",")):
                if part:
                    out[part.rsplit(".", 1)[-1]] = f"{module}.{part}"
        else:
            out[stmt["as"] or module.rsplit(".", 1)[-1]] = module
    return out


def _elixir_sources(
    parsed_files: dict[str, Any], source_map: dict[str, bytes] | None
) -> dict[str, str]:
    """``{path: source with whole-line comments removed}`` for every Elixir file."""
    out: dict[str, str] = {}
    for path, parsed in parsed_files.items():
        if getattr(parsed.file_info, "language", None) != "elixir":
            continue
        text = read_text_from(path, parsed, source_map)
        if text:
            out[path] = _COMMENT_LINE_RE.sub("", text)
    return out


class _Modules:
    """Module names to the file that declares them."""

    def __init__(self, index: dict[str, list[str]]) -> None:
        self._index = index
        self._by_tail: dict[str, set[str]] = {}
        for name in index:
            segments = name.split(".")
            for i in range(1, len(segments)):
                self._by_tail.setdefault(".".join(segments[i:]), set()).add(name)

    def file_of(
        self,
        name: str,
        aliases: dict[str, str],
        scopes: tuple[str, ...] = (),
        *,
        relative: bool = False,
    ) -> str | None:
        """The file declaring *name* as written in a file with these *aliases*.

        An ``alias`` expands the name's first segment. Inside router scopes
        (*scopes*, outermost first) a name is relative to them, innermost
        first. Only a *relative* name, a route's, may also resolve by the
        unique module it is the tail of: a router writes ``UserController``
        under ``scope "/", AppWeb`` for ``AppWeb.UserController``. Anywhere
        else a bare name is complete, and ``{Registry, ...}`` in a child list
        is Elixir's, not a ``MyApp.Registry`` that happens to end the same.
        """
        head, _, rest = name.partition(".")
        if head in aliases:
            name = aliases[head] + (f".{rest}" if rest else "")
        for depth in range(len(scopes), -1, -1):
            hit = lookup_module(self._index, ".".join((*scopes[:depth], name)))
            if hit is not None:
                return hit
        if relative:
            owners = self._by_tail.get(name, set())
            if len(owners) == 1:
                return lookup_module(self._index, next(iter(owners)))
        return None


def _balanced_list(text: str, start: int) -> str:
    """The text of the ``[...]`` whose ``[`` is just before *start*, brackets
    nested inside it (``{Mod, keys: [:a]}``) included."""
    depth = 1
    for i in range(start, len(text)):
        if text[i] == "[":
            depth += 1
        elif text[i] == "]":
            depth -= 1
            if depth == 0:
                return text[start:i]
    return text[start:]


def _route_modules(text: str) -> list[tuple[tuple[str, ...], str]]:
    """``(scope prefixes, module)`` for each route macro in *text*."""
    out: list[tuple[tuple[str, ...], str]] = []
    scopes: list[tuple[int, str]] = []  # (indent, alias), outermost first
    for line in text.splitlines():
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip())
        while scopes and scopes[-1][0] >= indent:
            scopes.pop()
        route = _ROUTE_RE.match(line)
        if route is not None:
            out.append((tuple(alias for _, alias in scopes), route["module"]))
            continue
        scope = _SCOPE_RE.match(line)
        if scope is not None:
            scopes.append((indent, scope["module"]))
    return out


def _wired_modules(path: str, text: str, modules: _Modules) -> set[str]:
    """The files *text* wires by module name."""
    aliases = _aliases(text)
    files: set[str] = set()

    def wire(target: str | None) -> None:
        if target is not None:
            files.add(target)

    for scopes, name in _route_modules(text):
        wire(modules.file_of(name, aliases, scopes, relative=True))
    for plug in _PLUG_RE.finditer(text):
        wire(modules.file_of(plug["module"], aliases))
    for opening in _CHILDREN_RE.finditer(text):
        for name in _ALIAS_RE.findall(_balanced_list(text, opening.end())):
            wire(modules.file_of(name, aliases))
    if path == "mix.exs" or path.endswith("/mix.exs") or _is_config(path):
        # A Mix task evaluates these: every module they name is wired.
        for name in _ALIAS_RE.findall(text):
            wire(modules.file_of(name, aliases))
    return files


def _is_config(path: str) -> bool:
    return path.endswith(".exs") and "/config/" in f"/{path}"


def _add_implementation_edges(graph: nx.DiGraph, path: str, text: str, modules: _Modules) -> int:
    """A ``defimpl`` joins its protocol and the types it is for.

    The protocol dispatches to the implementation, which nothing names, so the
    edge runs both ways; the implementation also uses the type it is for.
    """
    aliases = _aliases(text)
    count = 0
    for impl in _DEFIMPL_RE.finditer(text):
        protocol = modules.file_of(impl["protocol"], aliases)
        if protocol is not None:
            count += _add_edge_if_new(graph, path, protocol)
            count += _add_edge_if_new(graph, protocol, path)
        for name in _ALIAS_RE.findall(impl["types"]):
            if (target := modules.file_of(name, aliases)) is not None:
                count += _add_edge_if_new(graph, path, target)
    return count


class _ElixirWiringHandler:
    def detect(self, dctx: DetectionContext) -> bool:
        return any(p.endswith((".ex", ".exs")) for p in dctx.path_set)

    def add_edges(
        self,
        graph: nx.DiGraph,
        parsed_files: dict[str, Any],
        ctx: ResolverContext,
        path_set: set[str],
    ) -> int:
        sources = _elixir_sources(parsed_files, ctx.source_map)
        if not sources:
            return 0
        modules = _Modules(module_index(ctx))
        count = 0
        for path, text in sources.items():
            for target in sorted(_wired_modules(path, text, modules)):
                count += _add_edge_if_new(graph, path, target)
            count += _add_implementation_edges(graph, path, text, modules)
        return count


HANDLERS: list[FrameworkHandler] = [_ElixirWiringHandler()]
