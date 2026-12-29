"""Which parts of an update a config.yaml / health-rules.json edit invalidates."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from repowise.core.pipeline.index_ahead import IndexAhead


@dataclass(frozen=True)
class ConfigChanges:
    """The stored config fingerprints against the live ones, split by area."""

    prev_fingerprint: str | None
    curr_fingerprint: str
    curr_dependency_fps: dict
    changed: bool
    traversal_changed: bool
    git_changed: bool
    health_changed: bool
    generation_changed: bool
    rebuild_required: bool


def retain_stale_buckets(
    stored: Any, current: dict[str, str], stale: Collection[str]
) -> dict[str, str]:
    """*current* with *stale* buckets' hashes kept from *stored* (#5944).

    A deferred-docs run finishes the traversal, git and health work a config
    edit asked for but not the page generation; stamping those buckets while
    leaving ``generation`` at its stored hash is what makes the next run see
    exactly the unfinished work. A stale bucket with no stored hash (legacy
    state, or a bucket the old index never tracked) is stamped with an empty
    sentinel so it still reads as changed instead of being stamped current.
    """
    if not stale:
        return current
    stored_map = stored if isinstance(stored, dict) else {}
    return {
        **current,
        **{bucket: stored_map.get(bucket, "") for bucket in stale},
    }


def _names_the_same_writer(repo_path: Path, state: dict, cfg: dict[str, Any]) -> bool:
    """Whether the generation settings moved only in naming the model that wrote the pages.

    ``generate`` can leave the provider it recorded, and the embedder it
    switched to from the keyless mock, out of the stamp; removing both lines
    makes the repo follow the default again. The pages were written with that
    model and, for the embedder, their vectors are in place, so none is owed.
    """
    from repowise.core.repo_config import config_dependency_fingerprints

    writer = {k: state.get(k) for k in ("provider", "model")}
    named = {k: cfg.get(k) for k in writer}
    if writer["provider"] is None or (named != writer and any(named.values())):
        return False
    unnamed = {k: v for k, v in cfg.items() if k not in writer}
    candidates = [unnamed, {**unnamed, **writer}]
    scope = state.get("index_scope") or {}
    embedder = (scope.get("provider") or {}).get("embedder")
    vectors = (scope.get("search") or {}).get("semantic")
    # The state does not say which embedding model made the vectors, so a config
    # that names one may still owe their rebuild.
    if (
        embedder
        and embedder == cfg.get("embedder")
        and vectors == "available"
        and not cfg.get("embedding_model")
    ):
        candidates.append({**unnamed, "embedder": "mock"})
    stored = state["config_dependency_fingerprints"].get("generation")
    return any(
        config_dependency_fingerprints(repo_path, config=c)["generation"] == stored
        for c in candidates
    )


def classify_config_changes(
    repo_path: Path, state: dict, cfg: dict[str, Any], index_ahead: IndexAhead | None = None
) -> ConfigChanges:
    """Compare the stored config fingerprints with the live ones (missing = unchanged).

    An index left ahead was written with its own config, so an edit taken back
    since reads as changed too.
    """
    from repowise.cli.helpers import config_fingerprint
    from repowise.core.repo_config import (
        changed_config_dependencies,
        config_dependency_fingerprints,
    )

    prev_config_fp = state.get("config_fingerprint")
    curr_config_fp = config_fingerprint(repo_path)
    config_changed = prev_config_fp is not None and prev_config_fp != curr_config_fp
    curr_dependency_fps = config_dependency_fingerprints(repo_path, config=cfg)
    # The buckets are compared even when the broad fingerprint matches: a
    # deferred-docs run stamps the config file it read but leaves the
    # ``generation`` bucket's hash behind (#5944), and that stale bucket is
    # exactly what must still read as changed on the next run.
    changed_dependencies = changed_config_dependencies(
        state.get("config_dependency_fingerprints"), curr_dependency_fps
    )
    legacy_config_change = config_changed and changed_dependencies is None
    dependency_changes = changed_dependencies or set()
    if "generation" in dependency_changes and _names_the_same_writer(repo_path, state, cfg):
        dependency_changes.discard("generation")
    undone = index_ahead.undone(curr_dependency_fps) if index_ahead is not None else set()
    config_changed = config_changed or bool(undone)
    index_changes = dependency_changes | undone
    # Each area is invalidated by its own dependencies and by every area it
    # reads from: git reads the traversal, health and generation read both.
    traversal_config_changed = legacy_config_change or bool({"traversal", "other"} & index_changes)
    git_config_changed = traversal_config_changed or "git_history" in index_changes
    health_config_changed = git_config_changed or bool({"health", "other"} & index_changes)
    generation_config_changed = legacy_config_change or bool(
        {"traversal", "other", "git_history", "generation"} & index_changes
    )
    config_rebuild_required = config_changed and bool(
        legacy_config_change or index_changes - {"state_only"}
    )
    return ConfigChanges(
        prev_fingerprint=prev_config_fp,
        curr_fingerprint=curr_config_fp,
        curr_dependency_fps=curr_dependency_fps,
        # The health bucket also holds lines of .gitattributes, which the broad
        # fingerprint does not read.
        changed=config_changed or "health" in dependency_changes,
        traversal_changed=traversal_config_changed,
        git_changed=git_config_changed,
        health_changed=health_config_changed,
        generation_changed=generation_config_changed,
        rebuild_required=config_rebuild_required,
    )
