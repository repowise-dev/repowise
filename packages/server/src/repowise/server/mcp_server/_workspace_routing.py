"""Route path and symbol targets to the workspace repo that owns them.

Used by ``get_context``, ``get_symbol``, ``get_risk`` and ``get_health`` when
the server runs in workspace mode and the caller gave no ``repo``. Without it
a path from another repo silently answers about the default repo.

Rules, exact matches only:

- ``<alias>:<target>`` names the repo outright (``backend:src/app.py``,
  ``backend:src/app.py::App``). ``component:``, ``change:``, ``module:`` and
  ``package:`` stay target kinds, never repo prefixes.
- A path, or the file part of ``path::Name`` / ``path:120-140``, is served by
  the default repo when it exists there, as before. Otherwise it is routed to
  the one other repo whose checkout has it; when several do, the candidates
  are returned and nothing is guessed.
- A path in no repo falls through to the default repo, whose own not-found
  answer (suggestions, ``moved_to``) is kept; :func:`hint_misses` only adds a
  pointer to ``search_codebase``. In a change set it is a deleted file and
  gets no hint (:func:`settle_missing`).
- A bare identifier (``get_answer``, ``Client.send``) is looked up in the
  workspace store's symbol locator, by exact name or qualified name. The
  default repo keeps it when it has the symbol, a component of that name or
  a path of that name; otherwise it routes to the one other repo that has it,
  and several give candidates. A name no repo has, or one that is not
  identifier-shaped, stays with the default repo.
- Omission refs (``repowise#<hex>``) stay with the default repo here;
  ``get_symbol`` looks them up in every repo's omission store.

Path existence is checked on each repo's checkout, so path routing opens no
database. Ceiling: one ``exists()`` per non-default repo per missed path.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
from collections.abc import Awaitable, Callable, Collection, Sequence
from dataclasses import dataclass, replace
from pathlib import Path, PureWindowsPath
from typing import Any

from repowise.server.mcp_server import _caller_repo, _checkout, _state
from repowise.server.mcp_server._federation import Federation
from repowise.server.mcp_server._query_shape import _LINE_SUFFIX_RE, _is_path

_log = logging.getLogger("repowise.mcp")

_TARGET_KINDS = frozenset({"component", "change", "module", "package"})
# A dotted identifier: the only bare targets the symbol locator routes.
_IDENTIFIER_RE = re.compile(r"[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*")


_DENIED_REPO_MSG = "Repository is outside this credential's scope."


def _allowed_aliases() -> set[str] | None:
    """Aliases the current principal may read, or None when no repo gate applies."""
    from repowise.server.auth import (
        Action,
        authorize_repo,
        checks_repo_access,
        current_principal,
        get_authorizer,
    )

    principal = current_principal.get()
    registry = _state._registry
    if principal is None or registry is None:
        return None
    authorizer = get_authorizer()
    if not checks_repo_access(principal, authorizer):
        return None
    repo_id_fn = getattr(registry, "repo_id", None)
    return {
        alias
        for alias in registry.get_all_aliases()
        if authorize_repo(
            principal,
            (repo_id_fn(alias) if callable(repo_id_fn) else None, alias),
            Action.READ,
            authorizer,
        )
    }


@dataclass(frozen=True)
class Route:
    """Where one caller target is served."""

    target: str  # as the caller wrote it
    local: str  # the target inside its repo, any ``alias:`` prefix removed
    repo: str | None  # owning alias; None when unresolved
    routed: bool = False  # True when the repo came from a prefix or a lookup
    candidates: tuple[str, ...] = ()  # set when several repos have the path or name
    missed: bool = False  # no repo has the path; served by the default repo
    name: bool = False  # a bare symbol name, still to be looked up
    denial: str | None = None  # set when target resolves outside caller's scope

    @property
    def refusal(self) -> str | None:
        if self.denial is not None:
            return self.denial
        if self.repo is not None or not self.candidates:
            return None
        listed = ", ".join(self.candidates)
        return (
            f"'{self.target}' exists in several workspace repos ({listed}). "
            f"Name one: '{self.candidates[0]}:{self.local}', or pass repo=."
        )

    def card(self) -> dict[str, Any]:
        """The per-target entry for an unresolved route."""
        entry: dict[str, Any] = {"error": self.refusal}
        if self.candidates:
            entry["candidates"] = list(self.candidates)
        return entry


async def route_targets(targets: Sequence[str], *, paths_only: bool = False) -> list[Route] | None:
    """One :class:`Route` per target, or None outside workspace mode.

    ``paths_only`` reads every target without a path shape as a path anyway
    (``get_risk`` and ``get_health`` take only paths, and ``Makefile`` is one).
    """
    registry = _state._registry
    if registry is None:
        return None
    roots = _repo_roots()
    allowed = _allowed_aliases()
    visible_roots = (
        {alias: root for alias, root in roots.items() if alias in allowed}
        if allowed is not None
        else roots
    )
    default = registry.get_default_alias()
    routes = [
        _route_one(t, roots, default, paths_only, visible_roots=visible_roots, allowed=allowed)
        for t in targets
    ]
    names = [r.target for r in routes if r.name]
    if names and (len(visible_roots) > 1 or (visible_roots and default not in visible_roots)):
        owners = await _symbol_owners(names, visible_roots, default)
        routes = [_route_name(r, owners, visible_roots, default) if r.name else r for r in routes]
    if allowed is not None:
        routes = [
            Route(r.target, r.local, None, missed=r.missed, denial=_DENIED_REPO_MSG)
            if r.repo is not None and r.repo not in allowed
            else r
            for r in routes
        ]
    return routes


def needs_routing(routes: list[Route] | None) -> bool:
    """True when any target needs more than the default repo's plain path."""
    return routes is not None and any(r.routed or r.missed or r.repo is None for r in routes)


def note_unnamed_default(routes: list[Route]) -> None:
    """Mark the call for ``default_repo_note`` when the default answers a target that did not name it.

    Called with the final routes once the call goes on to answer them: a
    refusal, or a batch another repo answers alone, adds no note.
    """
    registry = _state._registry
    if registry is None:
        return
    default = registry.get_default_alias()
    if any(r.repo == default and not r.routed for r in routes):
        _checkout.note_default()


def repo_arg(alias: str) -> str:
    """The ``repo=`` value that serves routed *alias*: the caller's worktree for its own member.

    The bare alias would serve the member's main checkout, not the worktree.
    A source reference carries the alias casefolded, so case is not compared.
    """
    binding = _caller_repo.current()
    if (
        binding is not None
        and binding.checkout is not None
        and binding.alias is not None
        and alias.casefold() == binding.alias.casefold()
    ):
        return str(binding.checkout)
    return alias


def reference_repo(reference: dict[str, Any]) -> str:
    """The ``repo=`` value a follow-up by *reference* reads, from its ``repository``.

    The caller's worktree only for a reference an answer from that worktree
    built (its ``checkout`` mark); else the alias, the repository's own
    checkout. The path comes from the session, never from the reference.
    """
    alias = reference["repository"]
    worktree = repo_arg(alias)
    mark = reference.get("checkout")
    return worktree if isinstance(mark, str) and Path(mark) == Path(worktree) else alias


def single_repo(routes: list[Route]) -> str | None:
    """The one repo every route resolved to, or None."""
    repos = {r.repo for r in routes}
    return next(iter(repos)) if len(repos) == 1 and None not in repos else None


def one_repo_refusal(tool: str, routes: list[Route]) -> dict[str, Any]:
    """For a tool that answers about one repo per call: what each target resolved to.

    Names the per-repo calls when the targets span repos, else the unresolved
    targets' own refusals.
    """
    unresolved = [r for r in routes if r.repo is None]
    if unresolved:
        error = " ".join(r.refusal or "" for r in unresolved)
    else:
        groups = _group(routes)
        calls = "; ".join(
            f'{tool}(targets={[r.local for r in rs]!r}, repo="{repo_arg(alias)}")'
            for alias, rs in groups.items()
        )
        error = f"The targets span several workspace repos; {tool} reads one per call: {calls}."
    from repowise.server.mcp_server._savings.interaction import error_reply

    return error_reply(
        "not_found" if unresolved else "invalid_args",
        {
            "error": error,
            "routes": {
                r.target: {"candidates": list(r.candidates)} if r.candidates else {"repo": r.repo}
                for r in routes
            },
        },
    )


def settle_missing(routes: list[Route], changed: Collection[str]) -> list[Route]:
    """Serve ``changed`` paths no checkout has from the batch's one repo, else the default.

    A change set names deleted files, so for ``changed_files`` absence is not a
    typo; the tool's own history reading answers for them as before. Other
    missing targets keep the default-repo not-found path and its hint.
    """
    registry = _state._registry
    if registry is None:
        return routes
    default = registry.get_default_alias()
    repos = {r.repo for r in routes if r.repo is not None and not r.missed}
    home = next(iter(repos)) if len(repos) == 1 else default
    allowed = _allowed_aliases()
    if allowed is not None and home not in allowed:
        return [
            replace(r, repo=None, missed=False, denial=_DENIED_REPO_MSG)
            if r.missed and r.target in changed
            else r
            for r in routes
        ]
    return [
        replace(r, repo=home, routed=home != default, missed=False, denial=None)
        if r.missed and r.target in changed
        else r
        for r in routes
    ]


_MISS_HINT = (
    'Not in any workspace repo. Find it with search_codebase(query=..., repo="all"), '
    "then pass '<alias>:<path>'."
)


def _prefix_head(target: str) -> str | None:
    """The ``<alias>:`` head *target* is written with, or None when it has none."""
    head, sep, rest = _LINE_SUFFIX_RE.sub("", target).partition(":")
    head = head.strip()
    if not head or not sep or not rest:
        return None
    # Symbol references and target kinds are not repository prefixes.
    if rest.startswith(":") or head.casefold() in _TARGET_KINDS:
        return None
    # A path separator or Windows drive identifies a filesystem path.
    if "/" in head or "\\" in head:
        return None
    if Path(target).is_absolute() or PureWindowsPath(target).drive:
        return None
    return head


def _miss_hint(target: str) -> str:
    """Name an unknown repo prefix; keep the search hint for ordinary misses."""
    registry = _state._registry
    if registry is None:
        return _MISS_HINT
    head = _prefix_head(target)
    if head is None:
        return _MISS_HINT
    aliases = registry.get_all_aliases()
    allowed = _allowed_aliases()
    if allowed is not None:
        aliases = [a for a in aliases if a in allowed]
    if head.casefold() in {alias.casefold() for alias in aliases}:
        return _MISS_HINT
    return f"Unknown repository alias '{head}'. Available aliases: {', '.join(aliases)}."


def hint_misses(response: dict[str, Any], routes: list[Route]) -> None:
    """Add an alias or search hint to each missed target's not-found answer."""
    missed = {r.target: _miss_hint(r.target) for r in routes if r.missed and r.denial is None}
    if not missed:
        return
    cards = response.get("targets")
    if isinstance(cards, dict):
        for key, card in cards.items():
            if (
                key in missed
                and isinstance(card, dict)
                and (card.get("error") or card.get("unresolved_reason"))
            ):
                card["hint"] = missed[key]
    for item in response.get("unresolved") or ():
        if isinstance(item, dict) and item.get("target") in missed:
            item["hint"] = missed[item["target"]]
    if response.get("error") and not isinstance(cards, dict):
        response["hint"] = " ".join(dict.fromkeys(missed.values()))


def rekey_targets(response: dict[str, Any], routes: list[Route]) -> None:
    """Key the ``targets`` map by what the caller wrote, not the local form."""
    targets = response.get("targets")
    if not isinstance(targets, dict):
        return
    original = {r.local: r.target for r in routes}
    response["targets"] = {original.get(k, k): v for k, v in targets.items()}


async def run_grouped(
    routes: list[Route],
    call: Callable[[str, list[str]], Awaitable[dict[str, Any]]],
) -> dict[str, Any]:
    """Run ``call(repo_arg(alias), local_targets)`` once per repo; merge the ``targets`` maps.

    Cards keep the caller's target order and key; a routed card carries
    ``repo``. Top-level fields come from the default repo's call (else the
    first), with omission refs pooled so nothing dropped is unrecoverable.
    The calls run through :class:`Federation`: a repo that fails or times out
    is named in ``repos_failed`` and its cards say so, while the rest answer.
    A repo other than the caller's worktree runs in its own call slot.
    Cards carry their own freshness, so no repo-level check runs.
    """
    note_unnamed_default(routes)
    groups = _group([r for r in routes if r.repo is not None])
    local_targets = {
        alias: list(dict.fromkeys(r.local for r in rs)) for alias, rs in groups.items()
    }
    federation = Federation(aliases=list(groups), check_freshness=False)

    async def one(alias: str) -> dict[str, Any]:
        repo = repo_arg(alias)
        if repo != alias:  # the caller's worktree: its served_checkout is the response's
            return await call(repo, local_targets[alias])
        # Its own call slot: it must not clear the served_checkout the worktree
        # call running beside it sets.
        token = _checkout.open_call()
        try:
            return await call(repo, local_targets[alias])
        finally:
            _checkout.close_call(token)

    outcomes = await federation.run(lambda ctx: one(ctx.alias))
    results: dict[str, dict[str, Any]] = {ctx.alias: result for ctx, result in outcomes}

    default = _state._registry.get_default_alias() if _state._registry is not None else None
    lead = results.get(default) if default in results else next(iter(results.values()), {})
    merged: dict[str, Any] = {k: v for k, v in lead.items() if k != "targets"}
    for result in results.values():
        if result is not lead:
            _pool_omissions(merged, result)

    cards: dict[str, Any] = {}
    for r in routes:
        if r.repo is None:
            cards[r.target] = r.card()
            continue
        if r.repo not in results:
            cards[r.target] = {
                "repo": r.repo,
                "error": f"Repo '{r.repo}' did not answer; see repos_failed.",
            }
            continue
        result = results[r.repo]
        card = (result.get("targets") or {}).get(r.local)
        if card is None:
            card = {"error": result.get("error") or f"No result for '{r.local}'"}
        cards[r.target] = {"repo": r.repo, **card} if r.routed else card
    merged.setdefault("_meta", {})
    response = {"targets": cards, **merged}
    hint_misses(response, routes)
    return federation.annotate(response)


def default_repo_in_scope() -> bool:
    """True when no repo scope restriction blocks the default workspace repo."""
    registry = _state._registry
    if registry is None:
        return True
    allowed = _allowed_aliases()
    if allowed is None:
        return True
    return registry.get_default_alias() in allowed


def other_repo_roots() -> list[tuple[str, Path]]:
    """The non-default workspace repos and their checkouts; empty outside workspace mode.

    Where the caller's worktree answers in place of its member, the member's
    own checkout is one of the others.
    """
    registry = _state._registry
    if registry is None:
        return []
    default = registry.get_default_alias()
    allowed = _allowed_aliases()
    others = [
        (alias, root)
        for alias, root in _repo_roots().items()
        if alias != default and (allowed is None or alias in allowed)
    ]
    binding = _caller_repo.current()
    if binding is not None and binding.checkout is not None and binding.alias == default:
        base = Path(registry.workspace_root)
        others += [
            (e.alias, Path(os.path.normpath(base / e.path)))
            for e in registry.ws_config.repos
            if e.alias == default
        ]
    return others


# -- internals ---------------------------------------------------------------


def _repo_roots() -> dict[str, Path]:
    registry = _state._registry
    if registry is None:
        return {}
    base = Path(registry.workspace_root)
    roots = {e.alias: Path(os.path.normpath(base / e.path)) for e in registry.ws_config.repos}
    binding = _caller_repo.current()
    # The caller's worktree stands in for its member's checkout, so paths are
    # checked where the caller works; one into the member's main checkout no longer routes.
    if binding is not None and binding.checkout is not None and binding.alias in roots:
        roots[binding.alias] = binding.checkout
    return roots


def _route_one(
    target: str,
    roots: dict[str, Path],
    default: str,
    paths_only: bool,
    *,
    visible_roots: dict[str, Path] | None = None,
    allowed: Collection[str] | None = None,
) -> Route:
    if visible_roots is None:
        visible_roots = roots
    if target.partition(":")[0].casefold() in _TARGET_KINDS:
        return Route(target, target, default)
    alias, local = _split_prefix(target, roots)
    if alias is not None:
        if allowed is not None and alias not in allowed:
            return Route(target, local, None, denial=_DENIED_REPO_MSG)
        return Route(target, local, alias, routed=True)
    if allowed is not None and _prefix_head(target) is not None:
        # An unknown prefix is refused like an out-of-scope alias, so a scoped
        # caller cannot tell which aliases exist by the answer.
        return Route(target, target, None, denial=_DENIED_REPO_MSG)
    file_part = _LINE_SUFFIX_RE.sub("", target.split("::", 1)[0])
    if not file_part or file_part.startswith("repowise#"):
        return Route(target, target, default)
    if not (paths_only or "::" in target or _is_path(file_part)):
        return Route(target, target, default, name=bool(_IDENTIFIER_RE.fullmatch(target)))

    if Path(file_part).is_absolute():
        return _route_absolute(target, file_part, roots, default, allowed)
    if _exists(visible_roots.get(default), file_part):
        return Route(target, target, default)
    owners = tuple(
        a for a, root in visible_roots.items() if a != default and _exists(root, file_part)
    )
    if len(owners) == 1:
        return Route(target, target, owners[0], routed=True)
    if len(owners) > 1:
        return Route(target, target, None, candidates=owners)
    return Route(target, target, default, missed=True)


def _route_name(
    route: Route, owners: dict[str, list[str]], roots: dict[str, Path], default: str
) -> Route:
    """Route a bare symbol name by the repos the locator says hold it.

    *owners* carries the default repo for a name it keeps (see
    :func:`_symbol_owners`)."""
    repos = owners.get(route.target, [])
    if not repos or default in repos or _exists(roots.get(default), route.target):
        return Route(route.target, route.local, default)
    if len(repos) == 1:
        return Route(route.target, route.local, repos[0], routed=True)
    return Route(route.target, route.local, None, candidates=tuple(repos))


_store_lock = asyncio.Lock()


async def _symbol_owners(
    names: list[str], roots: dict[str, Path], default: str
) -> dict[str, list[str]]:
    """``name -> repos holding it``, in workspace order, from the workspace store.

    Refreshes the store first when a repo's index moved. A symbol in a file its
    repo excludes does not count, and a default-repo component of that name
    counts as the default repo having it. Empty when the store is unavailable,
    so every name stays with the default repo.
    """
    from repowise.core.workspace.store import refresh_workspace_store

    registry = _state._registry
    try:
        async with _store_lock:
            path = await refresh_workspace_store(registry.ws_config, Path(registry.workspace_root))
        if path is None:
            return {}
        return await asyncio.to_thread(_owners_from_store, path, names, roots, default)
    except Exception:
        _log.warning("Workspace store lookup failed", exc_info=True)
        return {}


def _owners_from_store(
    path: Path, names: list[str], roots: dict[str, Path], default: str
) -> dict[str, list[str]]:
    from repowise.core.exclusion import build_exclude_spec, is_excluded
    from repowise.core.workspace.store import lookup_symbols

    found_rows = lookup_symbols(path, names, components_of=default)
    if found_rows is None:
        return {}
    hits, default_components = found_rows
    owners: dict[str, list[str]] = {}
    # build_exclude_spec memoises by rule-file stamps; this keeps it to one
    # build per repo per call.
    specs: dict[str, Any] = {}
    for name in names:
        found: set[str] = {default} if name.casefold() in default_components else set()
        for alias, _symbol_id, file_path in hits.get(name, ()):
            if alias in found or alias not in roots:
                continue
            if alias not in specs:
                specs[alias] = build_exclude_spec(roots[alias])
            if not is_excluded(file_path, specs[alias]):
                found.add(alias)
        if found:
            owners[name] = [a for a in roots if a in found]
    return owners


def _route_absolute(
    target: str,
    file_part: str,
    roots: dict[str, Path],
    default: str,
    allowed: set[str] | None,
) -> Route:
    """An absolute path belongs to the repo whose checkout contains it."""
    path = Path(os.path.normpath(file_part))
    # Deepest root first: a nested repo owns its own files.
    for alias, root in sorted(roots.items(), key=lambda kv: -len(kv[1].parts)):
        if not _contains(root, path):
            continue
        if allowed is not None and alias not in allowed:
            local = path.relative_to(root).as_posix() + target[len(file_part) :]
            return Route(target, local, None, denial=_DENIED_REPO_MSG)
        if alias == default:
            return Route(target, target, default)
        local = path.relative_to(root).as_posix() + target[len(file_part) :]
        return Route(target, local, alias, routed=True)
    if allowed is not None:
        # Refused like a path in an out-of-scope checkout, so a scoped caller
        # cannot tell where the other checkouts are by the answer.
        return Route(target, target, None, denial=_DENIED_REPO_MSG)
    return Route(target, target, default, missed=True)


def _split_prefix(target: str, roots: dict[str, Path]) -> tuple[str | None, str]:
    head, sep, rest = target.partition(":")
    if not sep or not rest or rest.startswith(":") or Path(target).is_absolute():
        return None, target
    for alias in roots:
        if alias.casefold() == head.strip().casefold():
            return alias, rest
    return None, target


def _exists(root: Path | None, rel: str) -> bool:
    if root is None:
        return False
    norm = os.path.normpath(rel)
    if norm == ".." or norm.startswith(".." + os.sep):
        return False
    try:
        return (root / norm).exists()
    except (OSError, ValueError):
        return False


def _contains(root: Path, path: Path) -> bool:
    try:
        rel = os.path.relpath(os.path.normcase(path), os.path.normcase(root))
    except ValueError:  # another drive on Windows
        return False
    return rel == "." or not (rel == ".." or rel.startswith(".." + os.sep))


def _group(routes: list[Route]) -> dict[str, list[Route]]:
    groups: dict[str, list[Route]] = {}
    for r in routes:
        groups.setdefault(r.repo or "", []).append(r)
    return groups


def _pool_omissions(merged: dict[str, Any], other: dict[str, Any]) -> None:
    marker = other.get("omission_marker")
    if marker:
        merged["omission_marker"] = "\n".join(filter(None, [merged.get("omission_marker"), marker]))
    omitted = (other.get("_meta") or {}).get("omitted")
    if not isinstance(omitted, dict):
        return
    meta = merged.setdefault("_meta", {})
    mine = meta.get("omitted")
    if not isinstance(mine, dict):
        meta["omitted"] = omitted
        return
    mine["refs"] = list(dict.fromkeys([*(mine.get("refs") or []), *(omitted.get("refs") or [])]))
