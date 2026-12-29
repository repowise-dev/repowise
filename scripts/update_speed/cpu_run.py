"""Run one repowise command and write the CPU seconds each phase took.

    python cpu_run.py <out.json> <command> [arguments]

The phase table records wall time. This wraps it from outside, so a tree that is
being compared needs no support for it.
"""

from __future__ import annotations

import json
import sys
import time
from collections import defaultdict
from pathlib import Path

from repowise.core.pipeline.phase_timing import PhaseTimings


def record_cpu() -> dict[str, float]:
    """Add a CPU clock beside every phase's wall clock; the returned table fills up."""
    totals: dict[str, float] = defaultdict(float)
    started: dict[tuple[int, str], float] = {}
    wall_start, wall_stop = PhaseTimings.start, PhaseTimings.stop

    def start(self: PhaseTimings, phase: str) -> None:
        started.setdefault((id(self), phase), time.process_time())
        wall_start(self, phase)

    def stop(self: PhaseTimings, phase: str) -> None:
        wall_stop(self, phase)
        begun = started.pop((id(self), phase), None)
        if begun is not None:
            totals[phase] += time.process_time() - begun

    PhaseTimings.start, PhaseTimings.stop = start, stop
    return totals


def main() -> int:
    out, args = Path(sys.argv[1]), sys.argv[2:]
    phases = record_cpu()
    from repowise.cli.main import cli

    code = 0
    try:
        cli(args, standalone_mode=False)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else int(exc.code is not None)
    out.write_text(json.dumps({**phases, "total": time.process_time()}), encoding="utf-8")
    return code


if __name__ == "__main__":
    sys.exit(main())
