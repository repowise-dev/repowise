#!/usr/bin/env python3
"""Graph accuracy gate: build the call graph of pinned repositories and grade it.

    python scripts/graph_accuracy/run.py --keys keys.zip           # every repository
    python scripts/graph_accuracy/run.py --keys keys.zip gson hono # some of them
    python scripts/graph_accuracy/run.py --keys keys.zip --update-baseline

``--keys`` is a path or an https URL; ``GRAPH_ACCURACY_KEYS`` sets its default.
Exits 1 when a repository is worse than ``baseline.json``. Graph build CPU is
reported beside the baseline's and never fails the run.

The ``repowise`` on ``PYTHONPATH`` is the one graded, so another checkout can be
graded with this script. Repositories are fetched at the commit ``repos.toml``
pins and only read: none of their code is run. ``README.md`` has the rest.
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
import statistics
import subprocess
import sys
import time
import tomllib
import urllib.request
import zipfile
from collections import defaultdict
from collections.abc import Iterable
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from scoring import AnswerKey, CallEdge, Counts, Grade, regressions  # noqa: E402

DEFAULT_WORK_DIR = Path.home() / ".cache" / "repowise-graph-accuracy"

#: Repository content must not reach git's configuration or the file system
#: outside the checkout, and must read the same on every platform.
GIT_SAFE = (
    "-c", "core.hooksPath=/dev/null",
    "-c", "core.symlinks=false",
    "-c", "core.autocrlf=false",
    "-c", "core.longpaths=true",
)  # fmt: skip


@dataclass(frozen=True, slots=True)
class Measured:
    counts: Counts
    cpu_seconds: float
    not_judged: int


def fetch_repo(name: str, spec: dict[str, str], repos_dir: Path) -> Path:
    """The repository's files at its pinned commit, fetched on first use."""
    dest = repos_dir / name

    def git(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", *GIT_SAFE, "-C", str(dest), *args], capture_output=True, text=True
        )

    if dest.is_dir() and git("rev-parse", "HEAD").stdout.strip() == spec["commit"]:
        return dest
    dest.mkdir(parents=True, exist_ok=True)
    for step in (
        ("init", "--quiet"),
        ("fetch", "--quiet", "--depth", "1", spec["url"], spec["commit"]),
        ("checkout", "--quiet", "--force", spec["commit"]),
    ):
        done = git(*step)
        if done.returncode != 0:
            raise SystemExit(f"{name}: git {step[0]} failed: {done.stderr.strip()}")
    return dest


def fetch_keys(source: str, work_dir: Path) -> Path:
    """The key bundle on disk, downloaded when *source* is a URL.

    *source* may be a secret, so no message and no traceback repeats it.
    """
    if "://" not in source:
        if not Path(source).is_file():
            raise SystemExit("--keys names no file")
        return Path(source)
    if not source.startswith("https://"):
        raise SystemExit("--keys must be a path or an https URL")
    target = work_dir / "keys.zip"
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        with urllib.request.urlopen(source, timeout=60) as response:
            target.write_bytes(response.read())
    except (OSError, ValueError, http.client.HTTPException) as exc:
        raise SystemExit(f"could not download the answer keys: {type(exc).__name__}") from None
    return target


def call_edges(repo: Path) -> tuple[list[CallEdge], float]:
    """The graph's ``calls`` edges between symbols, and the CPU seconds its build took."""
    from repowise.core.ingestion import (
        ASTParser,
        FileTraverser,
        GraphBuilder,
        wire_tsconfig_resolver,
    )

    builder, parser = GraphBuilder(repo), ASTParser()
    for info in FileTraverser(repo).traverse():
        builder.add_file(parser.parse_file(info, Path(info.abs_path).read_bytes()))
    wire_tsconfig_resolver(builder, repo)
    started = time.process_time()
    graph = builder.build()
    cpu = time.process_time() - started

    edges = []
    for caller_id, callee_id, data in graph.edges(data=True):
        caller, callee = graph.nodes[caller_id], graph.nodes[callee_id]
        if data.get("edge_type") != "calls" or not (_is_symbol(caller) and _is_symbol(callee)):
            continue
        lines = data.get("call_lines") or ([data["call_line"]] if data.get("call_line") else [])
        edges.append(
            CallEdge(_declared_at(caller), _declared_at(callee), callee["name"], tuple(lines))
        )
    return edges, cpu


def _is_symbol(node: dict[str, Any]) -> bool:
    return node.get("node_type") == "symbol" and bool(node.get("file_path"))


def _declared_at(node: dict[str, Any]) -> tuple[str, int]:
    return node["file_path"].replace("\\", "/"), int(node.get("start_line") or 0)


def measure(name: str, repo: Path, keys: Path, edges_dir: Path | None) -> Measured:
    """Grade one repository, in a process of its own so that CPU is its own too."""
    import structlog

    structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(50))
    with zipfile.ZipFile(keys) as bundle:
        key = AnswerKey(json.loads(bundle.read(f"{name}.json")))
    edges, cpu = call_edges(repo.resolve())
    grade = key.grade(edges)
    if edges_dir is not None:
        write_edges(edges_dir / f"{name}.txt", grade)
    return Measured(grade.counts, round(cpu, 1), len(grade.not_judged))


def write_edges(path: Path, grade: Grade) -> None:
    """Every graded edge on a line, sorted, so two runs compare with ``diff -r``."""
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        f"{verdict}\t{caller}:{line} -> {callee}:{at}\n"
        for verdict in ("correct", "wrong", "missed", "not_judged")
        for caller, line, callee, at in sorted(getattr(grade, verdict))
    ]
    path.write_text("".join(lines), encoding="utf-8")


def in_git_checkout(path: Path) -> bool:
    path = path.expanduser().resolve()
    return any((folder / ".git").exists() for folder in (path, *path.parents))


def load_baseline(path: Path) -> tuple[str | None, dict[str, Measured]]:
    """The key bundle's digest and each repository's stored result."""
    if not path.exists():
        return None, {}
    stored = json.loads(path.read_text(encoding="utf-8"))
    return stored["keys_sha256"], {
        name: Measured(Counts(row["correct"], row["wrong"], row["expected"]), row["cpu_seconds"], 0)
        for name, row in stored["repos"].items()
    }


def write_baseline(path: Path, digest: str, results: dict[str, Measured]) -> None:
    rows = {
        name: {**asdict(m.counts), "cpu_seconds": m.cpu_seconds}
        for name, m in sorted(results.items())
    }
    text = json.dumps({"keys_sha256": digest, "repos": rows}, indent=2)
    path.write_text(text + "\n", encoding="utf-8")


def report(
    specs: dict[str, dict[str, str]], before: dict[str, Measured], after: dict[str, Measured]
) -> list[str]:
    """Print the tables; return one line per failure."""
    failures = []
    print("| Repository | Language | Correct | Wrong | Precision | Recall | Not judged | CPU s | |")
    print("|---|---|---|---|---|---|---:|---|---|")
    for name in sorted(after, key=lambda n: (specs[n]["language"], n)):
        new, old = after[name], before.get(name)
        problems = ["not in the baseline"] if old is None else regressions(old.counts, new.counts)
        verdict = "; ".join(problems)
        if problems:
            failures.append(f"{name}: {verdict}")
        elif old is not None and new.counts != old.counts:
            verdict = "moved, inside the limit"
        o, n = (old or new).counts, new.counts
        cells = (
            name,
            specs[name]["language"],
            _moved(o.correct, n.correct, "d"),
            _moved(o.wrong, n.wrong, "d"),
            _moved(o.precision, n.precision, ".3f"),
            _moved(o.recall, n.recall, ".3f"),
            str(new.not_judged),
            _moved((old or new).cpu_seconds, new.cpu_seconds, ".1f"),
            verdict,
        )
        print("| " + " | ".join(cells) + " |")
    print("\n| Language | Median precision | Median recall | Repositories |\n|---|---|---|---:|")
    for language, names in _by_language(specs, after).items():
        old_new = [
            _moved(
                statistics.median(getattr((before.get(n) or after[n]).counts, rate) for n in names),
                statistics.median(getattr(after[n].counts, rate) for n in names),
                ".3f",
            )
            for rate in ("precision", "recall")
        ]
        print(f"| {language} | {old_new[0]} | {old_new[1]} | {len(names)} |")
    cpu = [sum((before.get(n) or after[n]).cpu_seconds for n in after)]
    cpu.append(sum(m.cpu_seconds for m in after.values()))
    print(f"\nGraph build CPU: {_moved(cpu[0], cpu[1], '.1f')} s (reported, not gated)")
    return failures


def _moved(old: float, new: float, spec: str) -> str:
    """``new``, with ``old`` before it when they read differently."""
    was, now = format(old, spec), format(new, spec)
    return now if was == now else f"{was} -> {now}"


def _by_language(specs: dict[str, dict[str, str]], names: Iterable[str]) -> dict[str, list[str]]:
    groups: dict[str, list[str]] = defaultdict(list)
    for name in names:
        groups[specs[name]["language"]].append(name)
    return dict(sorted(groups.items()))


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description=__doc__.partition("\n")[0])
    ap.add_argument("names", nargs="*", help="repositories to grade (default: all)")
    ap.add_argument("--keys", default=os.environ.get("GRAPH_ACCURACY_KEYS"))
    ap.add_argument("--repos", type=Path, default=HERE / "repos.toml", help="the pinned list")
    ap.add_argument("--baseline", type=Path, default=HERE / "baseline.json")
    ap.add_argument("--update-baseline", action="store_true", help="store this run's results")
    ap.add_argument("--work-dir", type=Path, default=DEFAULT_WORK_DIR, help="holds the checkouts")
    ap.add_argument("--edges", type=Path, metavar="DIR", help="write every graded edge here")
    ap.add_argument("--jobs", type=int, default=4)
    args = ap.parse_args()
    if not args.keys:
        ap.error("no answer keys: pass --keys or set GRAPH_ACCURACY_KEYS (see README.md)")
    if args.edges and in_git_checkout(args.edges):
        ap.error("--edges must be outside a git checkout: the files hold answers from the keys")
    return args


def main() -> int:
    args = parse_args()
    specs = tomllib.loads(args.repos.read_text(encoding="utf-8"))
    names = args.names or list(specs)
    if unknown := sorted(set(names) - set(specs)):
        raise SystemExit(f"not in {args.repos.name}: {', '.join(unknown)}")

    keys = fetch_keys(args.keys, args.work_dir)
    digest = hashlib.sha256(keys.read_bytes()).hexdigest()
    stored_digest, before = load_baseline(args.baseline)
    if digest != stored_digest and not args.update_baseline:
        raise SystemExit("the answer keys are not the ones the baseline was made with")

    os.environ.update(OMP_NUM_THREADS="1", DO_NOT_TRACK="1")
    repos = {name: fetch_repo(name, specs[name], args.work_dir / "repos") for name in names}
    # Slowest first, so no process is left with a long build at the end.
    order = sorted(names, key=lambda n: -before[n].cpu_seconds if n in before else 0)
    with ProcessPoolExecutor(args.jobs, max_tasks_per_child=1) as pool:
        running = {n: pool.submit(measure, n, repos[n], keys, args.edges) for n in order}
        after = {name: future.result() for name, future in running.items()}

    failures = report(specs, before, after)
    if args.update_baseline:
        kept = before if digest == stored_digest else {}
        write_baseline(args.baseline, digest, {**kept, **after})
        print(f"\nBaseline written: {args.baseline}")
        return 0
    print("\n" + ("FAIL\n" + "\n".join(f"- {f}" for f in failures) if failures else "PASS"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
