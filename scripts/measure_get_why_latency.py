"""Latency of ``get_why`` over stdio, warm and cold, with its answers kept for diffing.

Cold: one fresh ``repowise mcp <repo> --no-workspace`` server per call, timing
the first call only (spawn and handshake excluded). Warm: one server, each case
called once to warm it, then timed ``--runs`` times. Reports the median, min
and max per case. ``--outputs`` writes each case's response text;
``--compare`` checks every response, warm and cold, against such a file, so a
speed change can show it answers byte for byte the same. A tool error stops
the run. Needs a real indexed repository and
does not run in CI.

    python scripts/measure_get_why_latency.py --repo . --runs 5 --outputs before.json
    python scripts/measure_get_why_latency.py --repo . --runs 5 --compare before.json
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import sys
import time
from pathlib import Path
from typing import Any

_WHY = "packages/server/src/repowise/server/mcp_server/tool_why"

#: The dashboard, then one call per other mode. Paths name files in this repository.
CASES: list[tuple[str, dict[str, Any]]] = [
    ("dashboard", {}),
    ("targets", {"targets": [f"{_WHY}/dashboard.py"]}),
    ("targets+history", {"targets": [f"{_WHY}/dashboard.py"], "include": ["history"]}),
    ("path", {"query": _WHY}),
    ("question", {"query": "why are the tool modules imported lazily"}),
    (
        "anchored question",
        {"query": "why does the dashboard cap stale rows", "targets": [f"{_WHY}/dashboard.py"]},
    ),
]


def _params(repo: str) -> Any:
    from mcp import StdioServerParameters

    return StdioServerParameters(
        command=sys.executable,
        args=["-m", "repowise.cli.main", "mcp", repo, "--no-workspace"],
        # The stdio client passes only a minimal environment by default.
        env={**os.environ, "DO_NOT_TRACK": "1"},
    )


async def _call(session: Any, args: dict[str, Any]) -> tuple[float, str]:
    started = time.perf_counter()
    result = await session.call_tool("get_why", args)
    elapsed = time.perf_counter() - started
    text = "".join(getattr(c, "text", "") for c in result.content)
    # A timed error is not an answer: stop instead of recording it. Repowise
    # reports most failures (no index, unknown repo) in the payload itself.
    if result.isError or "error" in json.loads(text or "{}"):
        raise RuntimeError(f"get_why({args}) failed: {text[:300]}")
    return elapsed, text


async def _cold(repo: str, args: dict[str, Any]) -> tuple[float, str]:
    from mcp import ClientSession
    from mcp.client.stdio import stdio_client

    async with stdio_client(_params(repo)) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        return await _call(session, args)


async def _warm(repo: str, runs: int) -> dict[str, tuple[list[float], list[str]]]:
    from mcp import ClientSession
    from mcp.client.stdio import stdio_client

    out: dict[str, tuple[list[float], list[str]]] = {}
    async with stdio_client(_params(repo)) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        for label, args in CASES:
            await _call(session, args)
            times, texts = [], []
            for _ in range(runs):
                elapsed, text = await _call(session, args)
                times.append(elapsed)
                texts.append(text)
            out[label] = (times, texts)
    return out


def _row(label: str, mode: str, times: list[float], stable: bool) -> str:
    return (
        f"| {label} | {mode} | {statistics.median(times):.2f} | {min(times):.2f} | "
        f"{max(times):.2f} | {'yes' if stable else 'NO'} |"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", default=".", help="An indexed repository")
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--skip-cold", action="store_true")
    parser.add_argument("--outputs", type=Path, help="Write each case's response text here")
    parser.add_argument("--compare", type=Path, help="Compare responses to an --outputs file")
    args = parser.parse_args()
    repo = str(Path(args.repo).resolve())

    lines = [
        "| Case | Mode | Median (s) | Min (s) | Max (s) | Same answer every run |",
        "|------|------|-----------:|--------:|--------:|:---------------------:|",
    ]
    seen: dict[str, list[str]] = {}
    for label, (times, texts) in asyncio.run(_warm(repo, args.runs)).items():
        seen[label] = texts
        lines.append(_row(label, "warm", times, len(set(texts)) == 1))
    if not args.skip_cold:
        for label, call_args in CASES:
            timed = [asyncio.run(_cold(repo, call_args)) for _ in range(args.runs)]
            seen[label] += [text for _, text in timed]
            lines.append(_row(label, "cold", [t for t, _ in timed], len(set(seen[label])) == 1))
    print("\n".join(lines))

    # Compare before writing, so one file can be both without passing itself.
    status = _compare(args.compare, seen) if args.compare else 0
    if args.outputs:
        first = {label: texts[0] for label, texts in seen.items()}
        args.outputs.write_text(json.dumps(first, indent=1), encoding="utf-8")
    return status


def _compare(path: Path, seen: dict[str, list[str]]) -> int:
    """1 unless every response of every case, warm and cold, matches *path*."""
    before = json.loads(path.read_text(encoding="utf-8"))
    differ = [label for label, texts in seen.items() if set(texts) != {before.get(label)}]
    print(
        f"\nCases whose every response matches {path.name}: "
        f"{len(seen) - len(differ)}/{len(seen)}"
        + (f"; differ: {', '.join(differ)}" if differ else "")
    )
    return 1 if differ else 0


if __name__ == "__main__":
    raise SystemExit(main())
