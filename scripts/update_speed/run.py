#!/usr/bin/env python3
"""Update speed check: one `repowise update` on two source trees, side by side.

    python scripts/update_speed/run.py --base ../repowise-main

Indexes a pinned repository once with the base tree, commits a one-line edit, and
runs the update from that same index with each tree in turn. Exits 1 when the tree
under test uses over 10% more CPU than the base, or when any stored row differs.

CPU seconds, not wall time, so other work on the machine matters less, and the
best of several runs. Worker processes are not counted: an edit this small starts
none that matter. ``README.md`` has the rest.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from store_diff import differences  # noqa: E402

#: A mid-size TypeScript repository whose edited file many others import and
#: whose Prisma schema gives the statement-site stage work to do.
REPO_URL = "https://github.com/ghostfolio/ghostfolio"
REPO_COMMIT = "f954fabc8d85db40106a23ed470c1c36c105ca11"
EDITED_FILE = "libs/common/src/lib/helper.ts"
#: Commits fetched, so the git stages read a realistic history.
HISTORY_DEPTH = 500

MAX_SLOWDOWN = 1.10
#: Stages under this many CPU seconds on both trees are left out of the table.
SHOWN_FROM = 0.1

INIT = [
    "init",
    "--embedder",
    "mock",
    "--no-prose",
    "--no-editor-setup",
    "--no-hook",
    "--no-agents",
    "--no-codex",
    "--no-claude-md",
    "--no-cost-tracking",
    "--no-workspace",
    "-y",
]
UPDATE = ["update", "--index-only"]

DEFAULT_WORK_DIR = Path.home() / ".cache"
#: The folder of its own under the work directory: what is in it gets deleted.
WORK_FOLDER = "repowise-update-speed"


def git(repo: Path, *args: str) -> str:
    """Run git with no hooks and a fixed identity and date, so commits are repeatable."""
    env = os.environ | {
        f"GIT_{role}_{field}": value
        for role in ("AUTHOR", "COMMITTER")
        for field, value in (
            ("NAME", "Update Speed"),
            ("EMAIL", "update-speed@example.invalid"),
            ("DATE", "2026-01-01T00:00:00Z"),
        )
    }
    safe = ("-c", "core.hooksPath=/dev/null", "-c", "core.autocrlf=false")
    done = subprocess.run(
        ["git", *safe, "-C", str(repo), *args], capture_output=True, text=True, env=env
    )
    if done.returncode != 0:
        raise SystemExit(f"git {args[0]} failed: {done.stderr.strip()}")
    return done.stdout


def child_env(tree: Path, home: Path) -> dict[str, str]:
    """The environment of a run with *tree*'s code. No setting is inherited: a
    configured database would receive the rows of this check."""
    kept = {
        name: value
        for name, value in os.environ.items()
        if not name.upper().startswith("REPOWISE_") and not name.upper().endswith("_API_KEY")
    }
    return kept | {
        "PYTHONPATH": os.pathsep.join(
            str(tree / "packages" / name / "src") for name in ("core", "server", "cli")
        ),
        "PYTHONHASHSEED": "0",
        "PYTHONUTF8": "1",
        # Settings of the person who runs this must not decide the result.
        "HOME": str(home),
        "USERPROFILE": str(home),
        "DO_NOT_TRACK": "1",
        # The background scan would write to the store while it is compared.
        "REPOWISE_COMMIT_HEALTH_BACKGROUND": "0",
        "REPOWISE_COMMIT_HEALTH_COMMITS": "1",
    }


def repowise(tree: Path, repo: Path, args: list[str], home: Path) -> dict[str, float]:
    """Run one command with *tree*'s code in *repo*; CPU seconds per phase."""
    out = home / "cpu.json"
    out.unlink(missing_ok=True)
    log = home / "last-run.log"
    with log.open("w", encoding="utf-8") as sink:
        done = subprocess.run(
            [sys.executable, str(HERE / "cpu_run.py"), str(out), *args],
            cwd=repo,
            env=child_env(tree, home),
            stdin=subprocess.DEVNULL,
            stdout=sink,
            stderr=subprocess.STDOUT,
        )
    if done.returncode != 0 or not out.exists():
        raise SystemExit(f"repowise {args[0]} failed with {tree}, see {log}")
    return json.loads(out.read_text(encoding="utf-8"))


def _has_commit(repo: Path, commit: str) -> bool:
    if not (repo / ".git").is_dir():  # else git would ask a repository above it
        return False
    found = subprocess.run(
        ["git", "-C", str(repo), "cat-file", "-e", f"{commit}^{{commit}}"], capture_output=True
    )
    return found.returncode == 0


def prepare(base: Path, work_dir: Path) -> tuple[Path, Path]:
    """The edited repository, and a copy of the index made before the edit."""
    repo, index = work_dir / "repo", work_dir / "index"
    if not _has_commit(repo, REPO_COMMIT):  # also after a download that failed
        repo.mkdir(parents=True, exist_ok=True)
        git(repo, "init", "--quiet")
        depth = ("--depth", str(HISTORY_DEPTH))
        git(repo, "fetch", "--quiet", *depth, REPO_URL, REPO_COMMIT)
    git(repo, "checkout", "--quiet", "--force", "--detach", REPO_COMMIT)
    shutil.rmtree(repo / ".repowise", ignore_errors=True)
    shutil.rmtree(index, ignore_errors=True)
    repowise(base, repo, INIT, work_dir)
    shutil.copytree(repo / ".repowise", index)

    edited = repo / EDITED_FILE
    text = edited.read_text(encoding="utf-8")
    head, found, tail = text.partition("return ")
    if not found:
        raise SystemExit(f"{EDITED_FILE} has no return statement to edit")
    edited.write_text(f"{head}return /* edited */ {tail}", encoding="utf-8", newline="\n")
    git(repo, "commit", "--quiet", "--message", "fix: one line", "--", EDITED_FILE)
    return repo, index


def update_once(tree: Path, repo: Path, index: Path, store: Path) -> dict[str, float]:
    """One update from the saved index; its store is kept at *store*."""
    shutil.rmtree(repo / ".repowise", ignore_errors=True)
    shutil.copytree(index, repo / ".repowise")
    cpu = repowise(tree, repo, UPDATE, store.parent)
    store.unlink(missing_ok=True)
    shutil.move(repo / ".repowise" / "wiki.db", store)
    return cpu


def best(runs: list[dict[str, float]]) -> dict[str, float]:
    """The run that used the least CPU, whole, so its stages belong together."""
    return min(runs, key=lambda run: run["total"])


def print_table(base: dict[str, float], head: dict[str, float]) -> None:
    print("| Stage | Base, CPU s | This tree, CPU s |\n|---|---:|---:|")
    stages = sorted(base.keys() | head.keys(), key=lambda s: -base.get(s, 0.0))
    for stage in stages:
        before, after = base.get(stage, 0.0), head.get(stage, 0.0)
        if max(before, after) >= SHOWN_FROM:
            print(f"| {stage} | {before:.2f} | {after:.2f} |")


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    ap.add_argument("--base", type=Path, required=True, help="the checkout to compare with")
    ap.add_argument("--head", type=Path, default=HERE.parents[1], help="default: this checkout")
    ap.add_argument("--runs", type=int, default=3, help="updates per tree")
    ap.add_argument(
        "--work-dir",
        type=Path,
        default=DEFAULT_WORK_DIR,
        help=f"where to put the {WORK_FOLDER} folder, default: %(default)s",
    )
    args = ap.parse_args()
    for tree in (args.base, args.head):
        if not (tree / "packages" / "core" / "src" / "repowise").is_dir():
            ap.error(f"{tree} is not a repowise checkout")
    return args


def main() -> int:
    args = parse_args()
    base, head, work = (
        args.base.resolve(),
        args.head.resolve(),
        args.work_dir.resolve() / WORK_FOLDER,
    )
    repo, index = prepare(base, work)
    trees = {"base": base, "head": head}
    cpu: dict[str, list[dict[str, float]]] = {name: [] for name in trees}
    for turn in range(args.runs):
        # Alternate who goes first, so neither always meets a cold cache.
        for name in sorted(trees, reverse=bool(turn % 2)):
            cpu[name].append(update_once(trees[name], repo, index, work / f"{name}.db"))

    before, after = best(cpu["base"]), best(cpu["head"])
    print_table(before, after)
    failures = differences(work / "base.db", work / "head.db")
    print(f"\nStored rows: {'different' if failures else 'equal'}")
    ratio = after["total"] / before["total"]
    print(f"Total CPU: {before['total']:.1f} -> {after['total']:.1f} s ({ratio - 1:+.0%})")
    if ratio > MAX_SLOWDOWN:
        failures.append(f"the update uses {ratio - 1:.0%} more CPU")
    print("\n" + ("FAIL\n" + "\n".join(f"- {f}" for f in failures) if failures else "PASS"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
