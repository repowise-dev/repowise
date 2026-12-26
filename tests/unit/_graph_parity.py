"""Patch a graph and build it in full, side by side, and compare everything.

:class:`PatchedRepo` keeps two trees with the same files: one is updated the way
``repowise update`` does it, from the last graph, and the other is built in full
after every edit. The parts are plain functions so a test with its own setup can
use just the comparison.
"""

from __future__ import annotations

import pickle
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from repowise.core.pipeline.incremental import build_repo_graph

#: Edges that are not one file resolving another.
_STRUCTURAL = frozenset({"defines", "has_method", "co_changes"})

Files = Mapping[str, str]
Graph = tuple[dict[str, Any], dict[tuple[str, str], Any]]


def write_files(root: Path, files: Mapping[str, str | None]) -> None:
    """Write each file; ``None`` deletes it, and the directories it leaves empty."""
    for rel, text in files.items():
        path = root / rel
        if text is None:
            path.unlink()
            # Like a checkout, which leaves no empty directory behind.
            parent = path.parent
            while parent != root and not any(parent.iterdir()):
                parent.rmdir()
                parent = parent.parent
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def _comparable(value: Any) -> Any:
    """*value* with its unordered parts in one order; a list keeps its own."""
    if isinstance(value, (set, frozenset)):
        return ("set", tuple(sorted((_comparable(v) for v in value), key=repr)))
    if isinstance(value, (list, tuple)):
        return tuple(_comparable(v) for v in value)
    if isinstance(value, dict):
        return tuple(sorted((k, _comparable(v)) for k, v in value.items()))
    return value


def graph_of(graph_builder: Any) -> Graph:
    """Every node and every edge with all its attributes."""
    g = graph_builder.graph()
    return (
        {n: _comparable(d) for n, d in g.nodes(data=True)},
        {(u, v): _comparable(d) for u, v, d in g.edges(data=True)},
    )


def snapshot(graph_builder: Any) -> dict[str, list]:
    """The rows the next update is seeded with."""
    g = graph_builder.graph()
    return {
        "nodes": [(n, dict(d)) for n, d in g.nodes(data=True)],
        "edges": [(u, v, dict(d)) for u, v, d in g.edges(data=True)],
    }


def differences(patched: Graph, full: Graph) -> list[str]:
    """One line per node or edge that is missing, extra or has another attribute."""
    out: list[str] = []
    for kind, ours, theirs in zip(("node", "edge"), patched, full, strict=True):
        out += [f"{kind} missing from the patch: {key}" for key in theirs.keys() - ours.keys()]
        out += [f"{kind} only in the patch: {key}" for key in ours.keys() - theirs.keys()]
        for key in ours.keys() & theirs.keys():
            if ours[key] != theirs[key]:
                changed = set(ours[key]) ^ set(theirs[key])
                out.append(f"{kind} {key} differs: {sorted(changed, key=repr)}")
    return sorted(out)


def _owner(node: str) -> str:
    return node.split("::", 1)[0]


def moved_files(before: Graph, after: Graph) -> set[str]:
    """Files whose resolved outgoing edges differ between two full graphs."""
    old, new = (
        {k: v for k, v in g[1].items() if dict(v).get("edge_type") not in _STRUCTURAL}
        for g in (before, after)
    )
    return {_owner(key[0]) for key in old.keys() | new.keys() if old.get(key) != new.get(key)}


class PatchedRepo:
    """A tree updated by patching, next to the same tree built in full."""

    def __init__(self, root: Path, files: Files) -> None:
        self._tree, self._oracle = root / "patched", root / "full"
        self.files = dict(files)
        for tree in (self._tree, self._oracle):
            write_files(tree, files)
        first = build_repo_graph(self._tree, [], collect_sources=True, cache_resolutions=True)[2]
        self._seed = pickle.dumps(snapshot(first))
        self.full = graph_of(first)
        self._sites = dict(first.external_call_sites)
        self._start = (self.files, self._seed, self.full, self._sites, self._caches())

    def _caches(self) -> dict[Path, bytes]:
        return {p: p.read_bytes() for p in (self._tree / ".repowise").glob("*") if p.is_file()}

    def rewind(self) -> None:
        """Go back to the first graph, as if no update had run."""
        files, self._seed, self.full, self._sites, caches = self._start
        self._write(files)
        for path, data in caches.items():
            path.write_bytes(data)

    def _write(self, files: Files) -> tuple[set[str], set[str]]:
        """Move both trees to *files*; the changed paths, and those added or removed."""
        edits: dict[str, str | None] = {p: t for p, t in files.items() if self.files.get(p) != t}
        edits.update((p, None) for p in self.files.keys() - files.keys())
        for tree in (self._tree, self._oracle):
            write_files(tree, edits)
        presence = set(self.files.keys() ^ files.keys())
        self.files = dict(files)
        return set(edits), presence

    def update(
        self, files: Files, again: frozenset[str] = frozenset()
    ) -> tuple[Any, list[str], set[str]]:
        """Move both trees to *files*. The diff also reports *again*, edits of an earlier
        update that are not committed yet.

        Returns the patch plan, how the updated graph differs from the full
        build, and the unedited files whose edges the edit truly moved.
        """
        changed, presence = self._write(files)
        updated = build_repo_graph(
            self._tree,
            [],
            collect_sources=True,
            seed_edges=pickle.loads(self._seed),
            patch_requested=True,
            cache_resolutions=True,
            changed_paths=changed | again,
            presence_changed=presence,
        )[2]
        rebuilt = build_repo_graph(self._oracle, [], collect_sources=True)[2]
        full = graph_of(rebuilt)
        moved = moved_files(self.full, full) - changed
        wrong = differences(graph_of(updated), full)
        # Package calls are kept beside the graph: an update replaces those of its scope.
        plan = updated.patch_plan
        kept = self._sites if plan.eligible else {}
        redone = {*plan.scope, *plan.removed}
        sites = {p: s for p, s in kept.items() if p not in redone} | updated.external_call_sites
        expected = rebuilt.external_call_sites
        wrong += [
            f"package calls of {p}: {sites.get(p)} for {expected.get(p)}"
            for p in sorted(sites.keys() | expected.keys())
            if (sites.get(p) or []) != (expected.get(p) or [])
        ]
        self._sites = sites
        self._seed, self.full = pickle.dumps(snapshot(updated)), full
        return updated.patch_plan, wrong, moved


def parse_in_process(monkeypatch: pytest.MonkeyPatch) -> None:
    """Parse without the worker pool, whose start costs more than a small repository.

    The parse function quiets structlog the first time a process runs it, which
    is meant for a worker. Here that process is the test session, and a module
    fixture would leave it quiet for every later test.
    """

    def run(parse: Any, items: list, workers: int, results: list, **_: Any) -> None:
        results[:] = [parse(item) for item in items]

    monkeypatch.setattr("repowise.core.pipeline.phases.ingestion.run_with_deadline", run)
    monkeypatch.setattr("repowise.core.worker_logging.quiet_worker_logs", lambda: None)
