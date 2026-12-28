"""Canonical, backward-compatible projection of an index's actual scope.

Writers persist this object in ``state.json:index_scope``.  Readers always go
through :func:`resolve_index_scope`, which also gives legacy state a stable,
conservative shape: missing evidence is ``unknown``/``None``, never inferred as
complete from a configured limit or from the absence of a finding.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from repowise.core.docs_mode import docs_mode_state_fields

INDEX_SCOPE_VERSION = 1

#: The one command that takes an Index only repo to full git history and
#: documentation. It needs no key: without a model the documentation is built
#: from code.
FAST_TO_FULL_COMMAND = "repowise update --full"


def fast_to_full_command(repo_alias: str | None = None) -> str:
    """:data:`FAST_TO_FULL_COMMAND`, aimed at one workspace repo when *repo_alias* is set."""
    return f"repowise update --repo {repo_alias} --full" if repo_alias else FAST_TO_FULL_COMMAND


#: The command that has a model write the documentation of an index that has
#: pages. An Index only repo has none yet, so it takes FAST_TO_FULL_COMMAND.
MODEL_COMMAND = "repowise generate"


def upgrade_command(scope: Mapping[str, Any] | None) -> str | None:
    """The fast-to-full command when *scope* is Index only (no documentation), else None."""
    if not isinstance(scope, Mapping):
        return None
    provenance = scope.get("content_provenance")
    # A fast run whose state predates the docs stamp is Index only too.
    if provenance == "none" or (provenance == "unknown" and scope.get("run_mode") == "fast"):
        return FAST_TO_FULL_COMMAND
    return None


def model_free(scope: Mapping[str, Any] | None) -> bool:
    """No model wrote *scope*'s documentation: Index only, or pages built from code."""
    return upgrade_command(scope) is not None or (
        isinstance(scope, Mapping) and scope.get("content_provenance") == "template"
    )


def model_command(scope: Mapping[str, Any] | None) -> str:
    """The command that has a model write *scope*'s documentation, for its mode."""
    return upgrade_command(scope) or MODEL_COMMAND


#: What the upgrade line names when no agent CLI on a paid plan is signed in.
NO_FREE_ROUTE = "a provider key or a local model"


@dataclass(frozen=True)
class FreeRoute:
    """A signed-in agent CLI billed to a plan quota: adding a model with no new spend.

    Found by ``repowise.core.providers.llm.subscription.detect_free_route``.
    *provider* is the ``--provider`` value, *cli_name* what the user calls it,
    *minutes* the estimated run time when the caller knows the page count.
    """

    provider: str
    cli_name: str
    minutes: int | None = None

    def uses(self, *, timed: bool = True) -> str:
        """``uses your Claude Code sign-in and plan quota, about 5 minutes``."""
        text = f"uses your {self.cli_name} sign-in and plan quota"
        if timed and self.minutes:
            unit = "minute" if self.minutes == 1 else "minutes"
            text += f", about {self.minutes} {unit}"
        return text


def answers_upgrade_line(
    scope: Mapping[str, Any] | None, route: FreeRoute | None = None
) -> str | None:
    """How an index with no model-written prose gets answers and docs; None once it has them.

    The one wording the MCP server, ``status`` and ``doctor`` share, as a
    whole sentence. With
    *route* it names the signed-in CLI and its plan quota, else it falls back
    to :data:`NO_FREE_ROUTE`. The server resolves its provider at start, hence
    the restart.
    """
    if not model_free(scope):
        return None
    fast = upgrade_command(scope)
    command = fast or MODEL_COMMAND
    if route is not None:
        return (
            f"For answers and docs, run `{command} --provider {route.provider}`; "
            f"it {route.uses()}. Then restart the MCP server."
        )
    no_reindex = "" if fast else " (no re-index)"
    return (
        f"For answers and docs, run `{command}`{no_reindex} with {NO_FREE_ROUTE}, "
        "then restart the MCP server."
    )


def answers_key_line(route: FreeRoute | None = None) -> str:
    """For an index a model already wrote, served with no model: what answers need."""
    if route is not None:
        return (
            f"Answers need a model: `repowise config set provider {route.provider}` "
            f"{route.uses(timed=False)}. Then restart the MCP server."
        )
    return (
        f"Answers need a model: set {NO_FREE_ROUTE} "
        "(`repowise config set provider`), then restart the MCP server."
    )


def upgrade_line(scope: Mapping[str, Any] | None, route: FreeRoute | None = None) -> str:
    """The line for any keyless index: the docs upgrade, else what answers need."""
    return answers_upgrade_line(scope, route) or answers_key_line(route)


# repo dir -> (identity of the files it was built from, scope). Every MCP
# response embeds this, so without a cache each one re-reads state.json and
# re-parses config.yaml. Keyed on mtime+size so an index rebuild invalidates it.
_SCOPE_CACHE: dict[str, tuple[tuple[Any, ...], dict[str, Any] | None]] = {}
_SCOPE_CACHE_MAX = 16


def _file_identity(path: Path) -> tuple[Any, ...]:
    try:
        stat = path.stat()
    except OSError:
        return ()
    return (stat.st_mtime_ns, stat.st_size)


def load_index_scope(repo_path: str | Path) -> dict[str, Any] | None:
    """Load a repository's scope; return ``None`` when no readable state exists."""
    repowise_dir = Path(repo_path) / ".repowise"
    state_file = repowise_dir / "state.json"
    config_file = repowise_dir / "config.yaml"

    key = str(repowise_dir)
    identity = (_file_identity(state_file), _file_identity(config_file))
    cached = _SCOPE_CACHE.get(key)
    if cached is not None and cached[0] == identity:
        # Callers embed this in a response that later passes get mutated.
        return deepcopy(cached[1])

    scope = _read_index_scope(state_file, config_file)
    if len(_SCOPE_CACHE) >= _SCOPE_CACHE_MAX:
        _SCOPE_CACHE.clear()
    _SCOPE_CACHE[key] = (identity, scope)
    return deepcopy(scope)


def _read_index_scope(state_file: Path, config_file: Path) -> dict[str, Any] | None:
    try:
        state = json.loads(state_file.read_text(encoding="utf-8"))
    except (OSError, TypeError, ValueError):
        return None

    try:
        import yaml
    except ImportError:
        return resolve_index_scope(state)
    try:
        config = yaml.safe_load(config_file.read_text(encoding="utf-8")) or {}
    except (OSError, TypeError, ValueError, yaml.YAMLError):
        config = {}
    return resolve_index_scope(state, config)


def _choice(value: Any, choices: set[str]) -> str:
    return value if isinstance(value, str) and value in choices else "unknown"


def _number(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _string(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


#: Dropped paths named per reason; the count stays exact. The scope is embedded
#: in editor files and orientation responses, so it carries a sample, not a
#: listing of every generated file in a codegen-heavy repo.
_DROPPED_PATHS_SHOWN = 20


def dropped_files_scope(stats: Any) -> dict[str, Any] | None:
    """What traversal dropped as generated, from its ``TraversalStats``.

    ``None`` when there are no stats, so a run that never walked the tree does
    not claim it dropped nothing.
    """
    paths = getattr(stats, "generated_files", None)
    if paths is None:
        return None
    ordered = sorted(paths)
    return {
        "generated": {
            "count": len(ordered),
            "paths": ordered[:_DROPPED_PATHS_SHOWN],
            "truncated": len(ordered) > _DROPPED_PATHS_SHOWN,
        }
    }


def _dropped_files(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, Mapping) or not isinstance(value.get("generated"), Mapping):
        return None
    generated = value["generated"]
    paths = generated.get("paths")
    return {
        "generated": {
            "count": _number(generated.get("count")),
            "paths": [str(p) for p in paths] if isinstance(paths, list) else [],
            "truncated": generated.get("truncated") is True,
        }
    }


def is_legacy_init_notice(message: str) -> bool:
    """Return True if *message* is an informational notice from an older init run.

    Before v0.56.0 (#3272), progress tips and file size-skips were emitted with
    warning weight and persisted into ``state["degraded"]``. #3272 reclassified
    them as notices so new init runs never persist them, but legacy indexes
    and subsequent updates carried them forward (#4224).
    """
    stripped = message.strip()
    return (
        stripped.startswith("Graph build can take several minutes")
        or stripped.startswith("Not indexed: ")
        or stripped == "...and more source files skipped on size"
    )


def prune_legacy_degraded_notices(messages: list[str]) -> list[str]:
    """Filter out legacy informational notices from a degraded messages list."""
    return [msg for msg in messages if not is_legacy_init_notice(str(msg))]


def clean_legacy_degraded_state(state: dict[str, Any]) -> None:
    """Prune legacy informational init notices from ``state`` in place (#4224)."""
    if "degraded" in state and isinstance(state["degraded"], list):
        pruned = prune_legacy_degraded_notices(state["degraded"])
        if pruned:
            state["degraded"] = pruned
        else:
            state.pop("degraded", None)
    if "index_scope" in state and isinstance(state["index_scope"], dict):
        analysis = state["index_scope"].get("analysis")
        if isinstance(analysis, dict) and isinstance(analysis.get("unavailable"), list):
            analysis["unavailable"] = prune_legacy_degraded_notices(analysis["unavailable"])


def resolve_index_scope(
    state: Mapping[str, Any] | None,
    config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Return the one machine-readable scope contract for every output surface."""
    state = state if isinstance(state, Mapping) else {}
    config = config if isinstance(config, Mapping) else {}
    stored = state.get("index_scope")
    scope = deepcopy(stored) if isinstance(stored, Mapping) else {}

    explicit_docs_mode = state.get("docs_mode")
    provenance = {
        "none": "none",
        "deterministic": "template",
        "llm": "model",
    }.get(explicit_docs_mode, "unknown")

    pages = scope.get("file_pages") if isinstance(scope.get("file_pages"), Mapping) else {}
    configured_cap = pages.get("configured_cap")
    if configured_cap is None and "max_file_pages" in config:
        configured_cap = _number(config.get("max_file_pages"))

    provider = scope.get("provider") if isinstance(scope.get("provider"), Mapping) else {}
    search = scope.get("search") if isinstance(scope.get("search"), Mapping) else {}
    analysis = scope.get("analysis") if isinstance(scope.get("analysis"), Mapping) else {}
    upgrade = state.get("full_upgrade")
    if not isinstance(upgrade, Mapping):
        upgrade = scope.get("upgrade") if isinstance(scope.get("upgrade"), Mapping) else {}

    run_mode = _choice(state.get("run_mode", scope.get("run_mode")), {"fast", "standard"})
    git_tier = _choice(state.get("git_tier", scope.get("git_tier")), {"essential", "full"})
    if isinstance(stored, Mapping):
        provenance = _choice(
            scope.get("content_provenance", provenance), {"none", "template", "model", "mixed"}
        )

    unavailable = analysis.get("unavailable", [])
    degraded = state.get("degraded", [])
    if isinstance(unavailable, list) and isinstance(degraded, list):
        unavailable = [*unavailable, *degraded]
    if isinstance(unavailable, list):
        unavailable = prune_legacy_degraded_notices(unavailable)
    skipped = analysis.get("skipped", [])
    return {
        "version": INDEX_SCOPE_VERSION,
        "run_mode": run_mode,
        "content_provenance": provenance,
        "git_tier": git_tier,
        "git_commit_cap": _number(scope.get("git_commit_cap", config.get("commit_limit"))),
        "git_history_coverage": (
            deepcopy(state.get("git_history_coverage"))
            if isinstance(state.get("git_history_coverage"), Mapping)
            else deepcopy(scope.get("git_history_coverage"))
            if isinstance(scope.get("git_history_coverage"), Mapping)
            else None
        ),
        "dropped_files": _dropped_files(scope.get("dropped_files")),
        # ``init --test-run``: the model wrote documentation for a sample of files.
        "test_run": scope.get("test_run") if isinstance(scope.get("test_run"), bool) else None,
        "file_pages": {
            "configured_cap": configured_cap,
            "effective_cap": _number(pages.get("effective_cap")),
            "eligible": _number(pages.get("eligible")),
            "generated": _number(pages.get("generated")),
            "omitted": _number(pages.get("omitted")),
        },
        "analysis": {
            "unavailable": sorted({str(v) for v in unavailable})
            if isinstance(unavailable, list)
            else [],
            "skipped": sorted({str(v) for v in skipped}) if isinstance(skipped, list) else [],
        },
        "upgrade": {
            "status": _choice(
                upgrade.get("status"),
                {"pending", "running", "resumable", "failed", "complete", "not_applicable"},
            ),
            "retryable": upgrade.get("retryable")
            if isinstance(upgrade.get("retryable"), bool)
            else None,
            "completed_stages": list(upgrade.get("completed_stages", []))
            if isinstance(upgrade.get("completed_stages"), list)
            else [],
            "next_stage": _string(upgrade.get("next_stage")),
        },
        "provider": {
            "name": _string(provider.get("name", state.get("provider"))),
            "model": _string(provider.get("model", state.get("model"))),
            "embedder": _string(provider.get("embedder", config.get("embedder"))),
            "reused": provider.get("reused") if isinstance(provider.get("reused"), bool) else None,
            "model_cost_possible": provider.get("model_cost_possible")
            if isinstance(provider.get("model_cost_possible"), bool)
            else None,
        },
        "search": {
            "full_text": _choice(search.get("full_text"), {"available", "unavailable", "pending"}),
            "semantic": _choice(search.get("semantic"), {"available", "unavailable", "pending"}),
            "next_command": _string(search.get("next_command")),
        },
    }


#: The env value that asks for the whole canonical scope on routine responses.
#: A routine response otherwise carries the compact digest: the full object is
#: roughly 900 characters, about a third of a small ``get_symbol`` reply.
CANONICAL_INDEX_SCOPE_PROJECTION = "full"

#: Degraded-analysis entries the compact scope names; the count stays exact and
#: the full list rides on the canonical scope.
_DEGRADED_ANALYSES_SHOWN = 3

_ANALYSIS_ID_RE = re.compile(r"[a-z][a-z0-9_]*")


def _free_text_last(entry: str) -> bool:
    """Sort key putting bare analysis ids (``health``) ahead of free-text run warnings."""
    return _ANALYSIS_ID_RE.fullmatch(entry) is None


#: Set to ``full`` to serve the canonical scope everywhere, as builds before
#: the compact projection did. The compatibility window for a reader that
#: parses the whole object and cannot yet ask for it by name.
INDEX_SCOPE_ENV = "REPOWISE_MCP_INDEX_SCOPE"


#: Upgrade states that mean the index is still being built. Reported ahead of
#: everything else: they explain the rest and they resolve on their own.
#: ``pending`` joins them only when the run had a provider (see
#: :func:`_upgrade_in_flight`).
_UPGRADE_IN_FLIGHT = frozenset({"running", "resumable"})

#: Search legs. A leg that is "pending" is not usable yet, which is a smaller
#: problem than one that failed but is not nothing.
_SEARCH_LEGS = ("full_text", "semantic")


def _section(scope: Mapping[str, Any], name: str) -> Mapping[str, Any]:
    """One sub-block of a scope, or an empty one when it is missing or junk."""
    section = scope.get(name)
    return section if isinstance(section, Mapping) else {}


def _upgrade_in_flight(upgrade: Mapping[str, Any], scope: Mapping[str, Any]) -> bool:
    """Whether the model upgrade is under way or waiting on a provider it has.

    Every run without a model stores ``pending`` (``update --full`` reads it),
    but with no provider nothing will ever take it up, so a keyless index is
    finished and reads by its evidence like any other.
    """
    status = upgrade.get("status")
    if status in _UPGRADE_IN_FLIGHT:
        return True
    return status == "pending" and bool(_section(scope, "provider").get("name"))


def _never_meant_to_exist(leg: str, scope: Mapping[str, Any]) -> bool:
    """Whether an unavailable search leg is the run's design, not a failure.

    A run that skipped generation has no pages to search. A keyless run (no
    provider, keyless or no embedder) never writes semantic vectors. A real
    embedder whose writes failed is neither, and stays degraded.
    """
    from repowise.core.providers.embedding.registry import KEYLESS_EMBEDDERS

    if "generation" in (_section(scope, "analysis").get("skipped") or ()):
        return True
    provider = _section(scope, "provider")
    return (
        leg == "semantic"
        and not provider.get("name")
        and (not provider.get("embedder") or provider.get("embedder") in KEYLESS_EMBEDDERS)
    )


def _is_degraded(upgrade: Mapping[str, Any], scope: Mapping[str, Any]) -> bool:
    """Whether some part of the index was meant to exist and does not."""
    search = _section(scope, "search")
    return (
        upgrade.get("status") == "failed"
        or bool(_section(scope, "analysis").get("unavailable"))
        or any(
            search.get(leg) == "unavailable" and not _never_meant_to_exist(leg, scope)
            for leg in _SEARCH_LEGS
        )
    )


def _is_partial(scope: Mapping[str, Any]) -> bool:
    """Whether the index is sound but does not yet cover everything."""
    search = _section(scope, "search")
    return (
        bool(_number(_section(scope, "file_pages").get("omitted")))
        or bool(_section(scope, "analysis").get("skipped"))
        or any(search.get(leg) == "pending" for leg in _SEARCH_LEGS)
    )


def _is_unexamined(scope: Mapping[str, Any]) -> bool:
    """Whether the evidence that would tell complete from partial is missing.

    A legacy index, or any state with no ``index_scope`` key, projects every
    one of these as ``unknown``/``None``. Reading that as "nothing is wrong"
    would turn absence of evidence into a claim of completeness, which is the
    one thing this module promises never to do.
    """
    search = _section(scope, "search")
    return _number(_section(scope, "file_pages").get("omitted")) is None or any(
        search.get(leg) == "unknown" for leg in _SEARCH_LEGS
    )


def _scope_status(scope: Mapping[str, Any]) -> str:
    """One word for how much of the intended index actually exists.

    Ordered worst-first on purpose: an index that is both mid-upgrade and
    missing pages reports the upgrade, because that is the condition that
    explains the rest and the one that will change on its own. ``complete``
    is last and is reached only when the evidence exists and is clean, so it
    never stands in for evidence that was merely never recorded — that is
    ``unknown``, which is a different answer and says so.
    """
    upgrade = _section(scope, "upgrade")
    if _upgrade_in_flight(upgrade, scope):
        return "upgrading"
    if _is_degraded(upgrade, scope):
        return "degraded"
    if _is_partial(scope):
        return "partial"
    if _is_unexamined(scope):
        return "unknown"
    return "complete"


def index_scope_fingerprint(scope: Mapping[str, Any]) -> str:
    """A short stable digest of one canonical scope.

    Two responses carrying the same fingerprint were built against the same
    scope, so a caller holding the full object from an earlier call knows its
    copy still describes this one — without either side resending it.

    sha256 over the canonical JSON, first 12 hex characters. No ``default``
    serializer: every field here is JSON-derived or passed through
    :func:`_number`/:func:`_string`/:func:`_choice`, and a fallback would let a
    future plain object stringify to its address and churn the digest every
    process while still looking valid. Raising is the better failure.
    """
    canonical = json.dumps(scope, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:12]


def compact_index_scope(scope: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """The routine-response projection of a canonical scope.

    Keeps what changes how an answer should be read — the run mode, where the
    prose came from, how much git there is, and whether the index is whole.
    The version, projection name and fingerprint stay on the whole object: they
    are the same on every response of a session, and an agent acts on none of
    them. The call that returns the whole object
    (``get_overview(include=["scope"])``) is documented, not repeated on every
    response: agents did not follow it. Everything else is a diagnostic, and a diagnostic that rides on every
    response is a tax, not a disclosure.

    The one exception is ``degraded_analyses``, carried only when non-empty:
    which analysis is missing changes what an answer means, and "health failed"
    and "the graph failed" are not the same warning. A long list is sampled,
    with its exact count.
    """
    if not isinstance(scope, Mapping):
        return None
    compact: dict[str, Any] = {
        "run_mode": scope.get("run_mode", "unknown"),
        "content_provenance": scope.get("content_provenance", "unknown"),
        "git_tier": scope.get("git_tier", "unknown"),
        "status": _scope_status(scope),
    }
    unavailable = _section(scope, "analysis").get("unavailable")
    if unavailable:
        entries = list(unavailable)
        if len(entries) > _DEGRADED_ANALYSES_SHOWN:
            entries.sort(key=_free_text_last)
        shown = entries[:_DEGRADED_ANALYSES_SHOWN]
        compact["degraded_analyses"] = shown
        if len(unavailable) > len(shown):
            compact["degraded_analyses_total"] = len(unavailable)
            compact["degraded_analyses_emitted"] = len(shown)
            compact["degraded_analyses_reduced_reason"] = "compact_projection"
    # Only an Index only repo carries it, so no other response grows.
    command = upgrade_command(scope)
    if command:
        compact["upgrade_command"] = command
    return compact


def stamp_index_scope(
    state: dict[str, Any],
    config: Mapping[str, Any] | None = None,
    **updates: Any,
) -> dict[str, Any]:
    """Merge *updates* into and persist the canonical projection in ``state``."""
    scope = resolve_index_scope(state, config)
    for key, value in updates.items():
        if isinstance(value, Mapping) and isinstance(scope.get(key), Mapping):
            scope[key] = {**scope[key], **value}
        else:
            scope[key] = value
    state["index_scope"] = scope
    return scope


def withdraw_model_claim(
    state: dict[str, Any], config: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """Record in *state* that no model wrote any page: the wiki is still built from code."""
    state.pop("provider", None)
    state.pop("model", None)
    # A finished upgrade would outrank the pending one recorded below.
    state.pop("full_upgrade", None)
    state.update(docs_mode_state_fields("deterministic"))
    return stamp_index_scope(
        state,
        config,
        content_provenance="template",
        provider={"name": None, "model": None, "model_cost_possible": False},
        upgrade={"status": "pending", "retryable": True, "next_stage": "generation"},
    )


def file_page_scope(
    *, configured_cap: int | None, eligible: int, generated_pages: list[Any] | None
) -> dict[str, int | None]:
    """Build configured/effective/achieved file-page figures for one run."""
    generated = sum(1 for page in (generated_pages or []) if page.page_type == "file_page")
    return file_page_counts(configured_cap=configured_cap, eligible=eligible, generated=generated)


def file_page_counts(
    *, configured_cap: int | None, eligible: int, generated: int
) -> dict[str, int | None]:
    """The file-page figures from counts, for a run that holds no page list."""
    from repowise.core.generation.selection import auto_file_page_cap

    effective = configured_cap
    if configured_cap is None:
        effective = auto_file_page_cap(eligible)
    elif configured_cap == 0:
        effective = None
    return {
        "configured_cap": configured_cap,
        "effective_cap": effective,
        "eligible": eligible,
        "generated": generated,
        "omitted": max(0, eligible - generated),
    }
