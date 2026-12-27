"""``python -m tests.integration.update_parity.replay <update|fresh> <repo> <out> <commit>...``

Leaves the store of each commit in ``<out>/<commit>``: ``update`` indexes the first commit
and updates from one to the next, ``fresh`` indexes each from nothing.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

INIT = ("init", "-y", "--no-prose", "--embedder", "mock", "--no-editor-setup", "--no-hook",
        "--no-agents", "--no-workspace")  # fmt: skip
UPDATE = ("update", "--index-only", "--no-workspace", "--no-agents")


def _run(repo: Path, args: tuple[str, ...]) -> None:
    """In a process of its own, as a user runs it: some answers are kept per process."""
    env = {
        **os.environ,
        "REPOWISE_DB_URL": f"sqlite+aiosqlite:///{(repo / '.repowise' / 'wiki.db').as_posix()}",
    }
    subprocess.run(
        [sys.executable, "-m", "repowise.cli.main", *args, str(repo)], env=env, check=True
    )


def _keep(store: Path, out: Path) -> None:
    shutil.copytree(store, out, ignore=shutil.ignore_patterns("wiki.db*", "*.lock*", "lancedb*"))
    # Through SQLite, or rows still in the write-ahead log stay behind.
    with (
        closing(sqlite3.connect(store / "wiki.db")) as source,
        closing(sqlite3.connect(out / "wiki.db")) as target,
    ):
        source.backup(target)


def main(kind: str, source: Path, out: Path, commits: list[str]) -> None:
    for i, commit in enumerate(commits):
        if i == 0 or kind == "fresh":
            repo = out / f"work{i}" / "repo"
            shutil.copytree(source, repo)
            # Owners are stored under a digest with this key, drawn anew for each store.
            (repo / ".repowise").mkdir()
            (repo / ".repowise" / "events.key").write_text("0" * 64, encoding="utf-8")
        subprocess.run(["git", "checkout", "-q", commit], cwd=repo, check=True)
        _run(repo, INIT if i == 0 or kind == "fresh" else UPDATE)
        _keep(repo / ".repowise", out / commit)


if __name__ == "__main__":
    main(sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4:])
