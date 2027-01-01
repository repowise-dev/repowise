"""``python -m tests.integration.update_parity.replay <plan.json>``: index and update, keeping stores.

The plan is ``{"source": repo, "work": folder, "chains": [...]}``. A chain is
``{"first": commit, "out": folder, "updates": [[commit, folder, killed_at], ...]}``: a fresh
index of the first commit, then an update to each next one. The store of every commit goes to
its folder. Chains with the same first commit share its index.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

from .killed import KILLED

INIT = ("init", "-y", "--no-prose", "--embedder", "mock", "--no-editor-setup", "--no-hook",
        "--no-agents", "--no-workspace")  # fmt: skip
UPDATE = ("update", "--index-only", "--no-workspace", "--no-agents")


def _run(repo: Path, args: tuple[str, ...], killed_at: str | None = None) -> None:
    """In a process of its own, as a user runs it: some answers are kept per process."""
    env = {
        **os.environ,
        "REPOWISE_DB_URL": f"sqlite+aiosqlite:///{(repo / '.repowise' / 'wiki.db').as_posix()}",
    }
    program = (
        ["repowise.cli.main"]
        if killed_at is None
        else ["tests.integration.update_parity.killed", killed_at]
    )
    code = subprocess.run([sys.executable, "-m", *program, *args, str(repo)], env=env).returncode
    expected = 0 if killed_at is None else KILLED
    if code != expected:
        raise SystemExit(f"{program} {args[0]} ended with {code}, not {expected}")


def _keep(store: Path, out: Path) -> None:
    shutil.copytree(store, out, ignore=shutil.ignore_patterns("wiki.db*", "*.lock*", "lancedb*"))
    # Through SQLite, or rows still in the write-ahead log stay behind.
    with (
        closing(sqlite3.connect(store / "wiki.db")) as source,
        closing(sqlite3.connect(out / "wiki.db")) as target,
    ):
        source.backup(target)


def _checkout(repo: Path, commit: str) -> None:
    subprocess.run(["git", "checkout", "-q", commit], cwd=repo, check=True)


def _first_index(source: Path, work: Path, commit: str) -> Path:
    """The repository at *commit* with a fresh index, made once and put back for each chain."""
    repo, kept = work / commit / "repo", work / commit / "first"
    if kept.exists():
        shutil.rmtree(repo / ".repowise")
        shutil.copytree(kept, repo / ".repowise")
        _checkout(repo, commit)
        return repo
    shutil.copytree(source, repo)
    _checkout(repo, commit)
    # Owners are stored under a digest with this key, drawn anew for each store.
    (repo / ".repowise").mkdir()
    (repo / ".repowise" / "events.key").write_text("0" * 64, encoding="utf-8")
    _run(repo, INIT)
    shutil.copytree(repo / ".repowise", kept)
    return repo


def main(plan: dict) -> None:
    for chain in plan["chains"]:
        repo = _first_index(Path(plan["source"]), Path(plan["work"]), chain["first"])
        store = repo / ".repowise"
        if not Path(chain["out"]).exists():
            _keep(store, Path(chain["out"]))
        for commit, out, killed_at in chain["updates"]:
            _checkout(repo, commit)
            if killed_at is not None:
                _run(repo, UPDATE, killed_at)
                # As if the next update came hours later: one within the hour spares them.
                for left in store.glob("*.tmp"):
                    os.utime(left, (1, 1))
            _run(repo, UPDATE)
            _keep(store, Path(out))


if __name__ == "__main__":
    main(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")))
