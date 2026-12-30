"""Run both sides of a replay at once and compare what they stored."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from collections.abc import Iterable
from contextlib import suppress
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path

from repowise.core.workspace.config import WORKSPACE_CEILING_ENV_VAR

from .fixture_repo import changed_files
from .known_differences import Known, Stores
from .store_compare import Difference, compare

_REPO_ROOT = Path(__file__).parents[3]
# Both sides run at once, so one deadline does. It ends before pytest's, which would
# leave the processes behind.
DEADLINE = 800
PYTEST_TIMEOUT = 900


@dataclass(frozen=True)
class Replayed:
    """The stores after one commit, and the fresh one of the commit before."""

    name: str
    stores: Stores
    before: Path
    changed: frozenset[str]

    @cached_property
    def compared(self) -> tuple[list[Difference], set[str]]:
        return compare(self.stores.update, self.stores.fresh, self.changed)

    @cached_property
    def moved(self) -> list[Difference]:
        """What the commit changes in a fresh index."""
        return compare(self.before, self.stores.fresh, self.changed)[0]

    def unlisted(self, known: Iterable[Known]) -> list[Difference]:
        """The differences no entry of *known* covers."""
        return [
            found
            for found in self.compared[0]
            if not any(k.covers(found, self.name, self.stores) for k in known)
        ]


def run(out: Path, sides: dict[str, list[dict]]) -> None:
    """Replay the chains of each side (``replay.py``) from the repository ``out/source``."""
    env = {**os.environ, "DO_NOT_TRACK": "1", WORKSPACE_CEILING_ENV_VAR: str(out)}
    processes = {}
    # Fixed hash seeds, one per side: a result that hangs on the order of a set fails on
    # every run.
    for seed, (side, chains) in enumerate(sides.items()):
        plan = out / f"{side}.json"
        work = out / f"work-{side}"
        plan.write_text(
            json.dumps({"source": str(out / "source"), "work": str(work), "chains": chains}),
            encoding="utf-8",
        )
        with (out / f"{side}.log").open("w", encoding="utf-8") as sink:
            processes[side] = subprocess.Popen(
                [sys.executable, "-m", "tests.integration.update_parity.replay", str(plan)],
                cwd=_REPO_ROOT,
                env={**env, "PYTHONHASHSEED": str(seed), "PYTHONIOENCODING": "utf-8"},
                stdout=sink,
                stderr=subprocess.STDOUT,
            )
    deadline = time.monotonic() + DEADLINE
    try:
        for side, process in processes.items():
            code = None  # out of time: the log below says how far it came
            with suppress(subprocess.TimeoutExpired):
                code = process.wait(timeout=max(1, deadline - time.monotonic()))
            log = (out / f"{side}.log").read_text(encoding="utf-8", errors="replace")
            assert code == 0, f"{side}:\n{log[-4000:]}"
    finally:
        for process in processes.values():
            if process.poll() is None:
                process.kill()
                process.wait()


def replay(
    out: Path, chains: list[tuple[str, list[tuple[str, str, str | None]]]]
) -> dict[str, Replayed]:
    """Update along each chain, index every commit afresh, and pair the stores by name.

    A chain is its first commit, the same for all, and ``(name, commit, killed_at)`` for
    each update.
    """
    fresh = out / "fresh"
    commits = dict.fromkeys(c for first, steps in chains for c in (first, *(s[1] for s in steps)))
    updates = [
        {
            "first": first,
            "out": str(out / "update" / "first"),
            "updates": [[c, str(out / "update" / name), killed] for name, c, killed in steps],
        }
        for first, steps in chains
    ]
    indexes = [{"first": c, "out": str(fresh / c), "updates": []} for c in commits]
    run(out, {"update": updates, "fresh": indexes})
    found = {}
    for first, steps in chains:
        earlier = [out / "update" / "first"]
        found["first"] = Replayed(
            "first", Stores(earlier[0], fresh / first), fresh / first, frozenset()
        )
        before = first
        for name, commit, _ in steps:
            store = out / "update" / name
            found[name] = Replayed(
                name,
                Stores(store, fresh / commit, tuple(earlier)),
                fresh / before,
                changed_files(out / "source", before, commit),
            )
            earlier.append(store)
            before = commit
    return found


def shown(differences: list[Difference]) -> str:
    """Table and column, key, and both values of the first differences."""
    return "\n".join(
        f"{d.label}  {d.row}\n    update: {str(d.left)[:300]}\n    fresh:  {str(d.right)[:300]}"
        for d in differences[:20]
    )
