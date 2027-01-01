"""Run with uv run python scripts/benchmark_go_calls.py [trusted-package-dir].

The first run may download the pinned Go helper dependencies. The target needs
a loadable Go module. Only build-selected non-test files in one package count.
The comparison is over unique caller/callee pairs. Closures, interface dispatch,
indirect calls, builtins and other packages are outside the oracle, so review
extra edges before treating them as false positives. Timing and Python allocation
peaks cover only the graph build (including parsing), excluding Go startup.
"""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import tempfile
import time
import tracemalloc
from collections import defaultdict
from pathlib import Path

HELPER = Path(__file__).with_name("go_calls")
SOURCE = """package sample
type Worker struct{}
type Other struct{}
func (w Worker) ExecuteJob() {}
func (o Other) ExecuteJob() {}
type Service struct{ Worker }
func Direct(w Worker) { w.ExecuteJob() }
func Control(o Other) { o.ExecuteJob() }
func Embedded(s Service) { s.ExecuteJob() }
func Lookup(m map[string]Worker) {
    w, ok := m["key"]
    if ok { w.ExecuteJob() }
}
"""


def graph(root, files):
    from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder
    from repowise.core.ingestion.source_reader import read_source

    parser, builder = ASTParser(), GraphBuilder(repo_path=root)
    symbols = defaultdict(list)
    for file in FileTraverser(root).traverse():
        if file.path not in files:
            continue
        source = read_source(root, file.path)
        if source is None:
            raise ValueError(f"Cannot read {file.path}")
        parsed = parser.parse_file(file, source)
        for sym in parsed.symbols:
            symbols[file.path, sym.start_line].append(sym.id)
        builder.add_file(parsed)
    edges = {(a, b) for a, b, d in builder.build().edges(data=True) if d["edge_type"] == "calls"}
    return {k: v[0] for k, v in symbols.items() if len(v) == 1}, edges


def score(pairs, names, actual):
    expected = set()
    unmapped = []
    for a, b in sorted(set(pairs)):
        if a not in names or b not in names:
            unmapped.append((a, b))
        else:
            expected.add((names[a], names[b]))
    hits = len(expected & actual)
    return dict(
        hits=hits,
        missing=sorted(expected - actual),
        extra=sorted(actual - expected),
        unmapped=unmapped,
        recall=hits / len(expected) if expected else None,
        direct_overlap=hits / len(actual) if actual else None,
    )


def precision(complete, names, actual, report):
    """Only score callers where every call has a comparable definition."""
    excluded = {a for a, _ in report["unmapped"]}
    callers = {names[a] for a in complete - excluded if a in names}
    measured = {edge for edge in actual if edge[0] in callers}
    correct = len(measured.difference(report["extra"]))
    return dict(
        complete_callers=len(callers),
        scored_edges=len(measured),
        precision=correct / len(measured) if measured else None,
    )


def measure(root):
    data = json.loads(
        subprocess.check_output(
            ["go", "run", "-mod=readonly", ".", str(root)],
            cwd=HELPER,
            env={**os.environ, "GOWORK": "off"},
            timeout=180,
        )
    )
    pairs = [tuple((p["File"], p["Line"]) for p in edge) for edge in data["Edges"] or []]
    with contextlib.redirect_stdout(sys.stderr):
        __import__("repowise.core.ingestion")  # Exclude first import from timing.
        tracemalloc.start()
        start = time.perf_counter()
        try:
            names, actual = graph(root, set(data["Files"]))
            elapsed = time.perf_counter() - start
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
    report = score(pairs, names, actual)
    complete = {(p["File"], p["Line"]) for p in data["Complete"] or []}
    return dict(
        skipped_calls=data["Skipped"],
        seconds=elapsed,
        peak_python_bytes=peak,
        **report,
        **precision(complete, names, actual, report),
    )


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        if len(sys.argv) > 1:
            root = Path(sys.argv[1]).resolve(strict=True)
        else:
            (root / "go.mod").write_text("module example.org/sample\n\ngo 1.22\n")
            (root / "sample.go").write_text(SOURCE)
        print(json.dumps(measure(root), indent=2))
