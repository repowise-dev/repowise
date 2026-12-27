"""Compare RepoWise calls with rust-analyzer on an isolated, offline crate.

Run with `uv run python scripts/benchmark_rust_calls.py`. Each probe is a
one-line function with a single call, marked just before its name. Definitions
occupy distinct lines. Keep this fixture ASCII so LSP positions coincide with
byte columns regardless of encoding negotiation. No Rust tools run on import.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

SOURCE = """pub struct Red;
pub struct Blue;
pub struct Paint { pub shade: Red }
impl Red {
    pub fn draw(&self) {}
}
impl Blue {
    pub fn draw(&self) {}
}
pub trait Render {
    fn render(&self);
}
impl Render for Red {
    fn render(&self) {}
}
pub fn direct() {}
pub fn free() { /*call*/direct(); }
pub fn red(x: Red) { x./*call*/draw(); }
pub fn blue(x: Blue) { x./*call*/draw(); }
pub fn field(x: Paint) { x.shade./*call*/draw(); }
pub fn borrowed(x: &Red) { x./*call*/draw(); }
pub fn bound(x: Red) { let y = x; y./*call*/draw(); }
pub fn implementation(x: Red) { x./*call*/render(); }
pub fn qualified(x: Red) { <Red as Render>::/*call*/render(&x); }
"""

# Keep the original eight probes stable for historical comparisons.
EXTENDED = """pub struct Wrapper(pub Red);
impl std::ops::Deref for Wrapper {
    type Target = Red;
    fn deref(&self) -> &Red { &self.0 }
}
pub fn generic<T: Render>(x: &T) { x./*call*/render(); }
pub fn constrained<T>(x: &T) where T: Render { x./*call*/render(); }
pub fn dynamic(x: &dyn Render) { x./*call*/render(); }
pub fn explicit<T: Render>(x: &T) { <T as Render>::/*call*/render(x); }
pub fn deref(x: Wrapper) { x./*call*/draw(); }
pub fn deref_ref(x: &Wrapper) { x./*call*/draw(); }
"""

_MARK = "/*call*/"


def probes(source: str) -> dict[int, int]:
    """Zero-based LSP positions selected before looking at any graph edges."""
    if not source.isascii():
        raise ValueError("The benchmark fixture must be ASCII")
    sites = {}
    for line, text in enumerate(source.splitlines()):
        if _MARK in text:
            if text.count(_MARK) != 1:
                raise ValueError("Use one probe per line")
            sites[line] = text.index(_MARK) + len(_MARK)
    return sites


def _read(stream: Any, inbox: queue.Queue[Any]) -> None:
    try:
        while True:
            size = None
            while (line := stream.readline()) not in (b"\r\n", b"\n"):
                if not line:
                    return
                if line.lower().startswith(b"content-length:"):
                    size = int(line.split(b":", 1)[1])
            if size is None:
                return
            inbox.put(json.loads(stream.read(size)))
    finally:
        inbox.put(None)


class _Server:
    """One outstanding request at a time, with an overall deadline."""

    def __init__(self, process: subprocess.Popen[bytes]) -> None:
        self.process = process
        self.inbox: queue.Queue[Any] = queue.Queue()
        self.deadline = time.monotonic() + 240
        self.ready = False
        self.sequence = 0
        threading.Thread(target=_read, args=(process.stdout, self.inbox), daemon=True).start()

    def send(self, **message: Any) -> None:
        payload = json.dumps({"jsonrpc": "2.0", **message}).encode()
        stream = self.process.stdin
        assert stream is not None
        stream.write(f"Content-Length: {len(payload)}\r\n\r\n".encode() + payload)
        stream.flush()

    def event(self) -> dict[str, Any]:
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("rust-analyzer exceeded the benchmark deadline")
        try:
            msg = self.inbox.get(timeout=remaining)
        except queue.Empty as err:
            raise TimeoutError("rust-analyzer did not respond in time") from err
        if msg is None:
            raise RuntimeError("rust-analyzer closed its output")
        if msg.get("method") == "experimental/serverStatus":
            self.ready = msg["params"]["quiescent"]
        if "id" in msg and "method" in msg:
            self.send(id=msg["id"], error={"code": -32601, "message": msg["method"]})
        return msg

    def request(self, method: str, **params: Any) -> Any:
        self.sequence += 1
        self.send(id=self.sequence, method=method, params=params)
        while True:
            msg = self.event()
            if "method" not in msg and msg.get("id") == self.sequence:
                if "error" in msg:
                    raise RuntimeError(msg["error"])
                return msg["result"]

    def initialize(self, root: Path) -> str:
        info = self.request(
            "initialize",
            processId=os.getpid(),
            rootUri=root.as_uri(),
            workspaceFolders=[{"uri": root.as_uri(), "name": root.name}],
            capabilities={"experimental": {"serverStatusNotification": True}},
            initializationOptions={
                "cargo": {"buildScripts": {"enable": False}},
                "cachePriming": {"enable": False},
                "procMacro": {"enable": False},
                "checkOnSave": False,
                "diagnostics": {"enable": False},
            },
        )
        self.send(method="initialized", params={})
        while not self.ready:
            self.event()
        return info.get("serverInfo", {}).get("version", "unknown")


def _local_line(result: Any, uri: str) -> int | None:
    locations = result if isinstance(result, list) else [result]
    if len(locations) != 1 or not locations[0]:
        return None
    loc = locations[0]
    if loc.get("uri", loc.get("targetUri")) != uri:
        return None
    span = loc.get("range", loc.get("targetSelectionRange"))
    return span["start"]["line"]


def definitions(path: Path, sites: dict[int, int]) -> tuple[str, dict[int, int | None]]:
    root = path.parent.parent
    with subprocess.Popen(
        ["rust-analyzer"],
        cwd=root,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        env={**os.environ, "CARGO_NET_OFFLINE": "true"},
    ) as process:
        try:
            client = _Server(process)
            version = client.initialize(root)
            found = {}
            for line, col in sites.items():
                answer = client.request(
                    "textDocument/definition",
                    textDocument={"uri": path.as_uri()},
                    position={"line": line, "character": col},
                )
                found[line] = _local_line(answer, path.as_uri())
            return version, found
        finally:
            process.kill()


def graph(root: Path) -> tuple[dict[int, str], set[tuple[str, str]]]:
    from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder

    builder = GraphBuilder(repo_path=root)
    # LSP locations refer only to this fixture file. A line with multiple
    # declarations cannot identify a unique graph target.
    file = next(f for f in FileTraverser(root).traverse() if f.path == "src/lib.rs")
    parsed = ASTParser().parse_file(file, Path(file.abs_path).read_bytes())
    by_line: dict[int, list[str]] = defaultdict(list)
    for symbol in parsed.symbols:
        by_line[symbol.start_line - 1].append(symbol.id)
    symbols = {line: ids[0] for line, ids in by_line.items() if len(ids) == 1}
    builder.add_file(parsed)
    edges = builder.build().edges(data=True)
    return symbols, {(a, b) for a, b, d in edges if d["edge_type"] == "calls"}


def score(
    expected: dict[int, int | None], names: dict[int, str], edges: set[tuple[str, str]]
) -> dict[str, Any]:
    missing, wrong, skipped = [], [], []
    hits = 0
    for line, target in expected.items():
        if target is None or line not in names or target not in names:
            skipped.append(line + 1)
            continue
        caller, wanted = names[line], names[target]
        actual = {b for a, b in edges if a == caller}
        if wanted in actual:
            hits += 1
        else:
            missing.append((caller, wanted))
        wrong.extend((caller, other) for other in sorted(actual - {wanted}))
    return dict(
        sites=len(expected),
        checked=len(expected) - len(skipped),
        hits=hits,
        missing=missing,
        unexpected=wrong,
        skipped_lines=skipped,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--extended", action="store_true", help="include generic, trait and Deref probes"
    )
    source = SOURCE + (EXTENDED if parser.parse_args().extended else "")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        (root / "Cargo.toml").write_text(
            '[package]\nname="probe"\nversion="0.1.0"\nedition="2021"\n[workspace]\n'
        )
        path = root / "src/lib.rs"
        path.parent.mkdir()
        path.write_text(source)
        version, expected = definitions(path, probes(source))
        with contextlib.redirect_stdout(sys.stderr):
            report = score(expected, *graph(root))
        print(json.dumps({"rust_analyzer": version, **report}, indent=2))
        return int(
            not report["checked"]
            or any(report[k] for k in ("skipped_lines", "missing", "unexpected"))
        )


if __name__ == "__main__":
    raise SystemExit(main())
