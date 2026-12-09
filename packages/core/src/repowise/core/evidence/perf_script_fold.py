"""``perf script`` text folded into collapsed stacks whose frames name their file and line.

``perf profile`` records a Rust program with ``perf record --call-graph dwarf``
and prints it with ``perf script -F comm,pid,ip,sym,srcline --full-source-path
--inline``: one block per sample, a ``comm pid`` header, then the call chain
leaf first, each frame as a tab-indented ``ip symbol`` line followed by a
``  /abs/path/file.rs:42`` source line (`` (inlined)`` after it for a frame the
compiler inlined, which ``--inline`` lists as a frame of its own).

The fold writes the collapsed format ``evidence add`` already reads: one
``root;caller;leaf count`` line per distinct stack, each frame as ``symbol
(path:line)``, the shape py-spy's raw output has, so a Rust frame joins by its
line and demangled name (:func:`repowise.core.frame_resolver._rust`). A frame
whose source line perf could not find (``??:0``) keeps its name alone and sits
outside the checkout.

``perf record`` follows every process the command starts, so ``cargo run``
also samples cargo and the compiler. A process none of whose frames lies in
the checkout ran no code of the repository: its samples are left out of the
fold, else they would dilute every share, and its name is returned so the
caller can say so.
"""

from __future__ import annotations

import os
import posixpath
import re
from collections import Counter
from dataclasses import dataclass

# ``\t    55d5c0b1c2d3 xsv::cmd::stats::run`` (``+0x1f`` only with ``symoff``).
_FRAME_RE = re.compile(r"\t\s*[0-9a-f]+ (?P<sym>.*?)(?:\+0x[0-9a-f]+)?\s*$")
# ``  /work/xsv/src/cmd/stats.rs:120``, `` (inlined)`` after it for an inlined frame.
_SRCLINE_RE = re.compile(r" {2}(?P<path>\S.*?):(?P<line>\d+)(?: \(inlined\))?\s*$")
# ``xsv 1234`` (perf pads the command name): the pid is the header's last number.
_HEADER_RE = re.compile(r"\s*(?P<comm>\S.*?)\s+(?P<pid>\d+)(?:/\d+)?\s*$")


@dataclass(frozen=True)
class PerfFold:
    """The collapsed stacks, and the processes the fold kept and left out."""

    collapsed: str
    #: Command names of the processes whose samples were kept.
    kept: tuple[str, ...]
    #: Command names of the processes left out: none of their frames was in the checkout.
    dropped: tuple[str, ...]
    #: Samples read, kept or not.
    samples: int = 0


def _real(path: str) -> str:
    """*path* with symlinks resolved. perf runs on Linux only, so elsewhere (tests on
    Windows) the path is only normalised, never given a drive."""
    if os.name == "posix":
        return os.path.realpath(path)
    return posixpath.normpath(path.replace("\\", "/"))


def _under(path: str, root: str) -> bool:
    return path == root or path.startswith(root + "/")


def _source_path(path: str, root: str, cache: dict[str, str]) -> str:
    """*path* as an absolute path with symlinks resolved. A relative path (a crate
    built with a relative DWARF name) is the checkout's only when that file exists
    under *root*; any other stays as perf printed it, outside the checkout."""
    if path not in cache:
        candidate = path if os.path.isabs(path) else posixpath.join(root, path)
        if os.path.isabs(path) or os.path.isfile(candidate):
            cache[path] = _real(candidate)
        else:
            cache[path] = path
    return cache[path]


def _frame_text(sym: str, srcline: tuple[str, int] | None) -> str:
    # ``;`` separates frames: a Rust array type in a name (``[u8; 32]``) must not split one.
    name = sym.replace(";", ",") or "[unknown]"
    if srcline is None:
        return name
    return f"{name} ({srcline[0]}:{srcline[1]})"


def _samples(text: str) -> list[tuple[str, int, list[tuple[str, tuple[str, int] | None]]]]:
    """``(comm, pid, frames leaf first)`` per sample block of *text*."""
    samples: list[tuple[str, int, list[tuple[str, tuple[str, int] | None]]]] = []
    # Whether the last line was a frame still waiting for its source line.
    awaiting = False
    for line in text.splitlines():
        if not line.strip():
            awaiting = False
        elif line.startswith("\t"):
            frame = _FRAME_RE.match(line)
            awaiting = frame is not None and bool(samples)
            if awaiting:
                samples[-1][2].append((frame["sym"].strip(), None))
        elif awaiting and (src := _SRCLINE_RE.match(line)) is not None:
            awaiting = False
            if src["path"] != "??":
                frames = samples[-1][2]
                frames[-1] = (frames[-1][0], (src["path"], int(src["line"])))
        elif (header := _HEADER_RE.fullmatch(line)) is not None:
            awaiting = False
            samples.append((header["comm"], int(header["pid"]), []))
    return samples


def fold_perf_script(text: str, root: str) -> PerfFold:
    """*text* (``perf script`` output) as collapsed stacks, keeping the processes that
    ran code under *root* (the checkout, an absolute path)."""
    root = _real(root)
    # Keyed by pid and command name: ``cargo run`` execs the program in its own
    # pid, so cargo's samples before the exec are a process of their own here.
    # Ceiling: a thread the program renamed that ran no checkout code is left out too.
    stacks: dict[tuple[int, str], Counter[str]] = {}
    in_checkout: set[tuple[int, str]] = set()
    paths: dict[str, str] = {}
    for comm, pid, raw in _samples(text):
        key = (pid, comm)
        if not raw:
            continue
        frames = [
            (sym, (_source_path(src[0], root, paths), src[1]) if src else None) for sym, src in raw
        ]
        # A build script (``build.rs``, run as ``build-script-build``) is the build's, not the workload's.
        if not comm.startswith("build-script") and any(
            src is not None and _under(src[0], root) for _, src in frames
        ):
            in_checkout.add(key)
        stack = ";".join(_frame_text(sym, src) for sym, src in reversed(frames))
        stacks.setdefault(key, Counter())[stack] += 1
    lines = [
        f"{stack} {count}"
        for key in sorted(in_checkout)
        for stack, count in sorted(stacks[key].items())
    ]
    kept = {comm for _, comm in in_checkout}
    left_out = {comm for key in stacks if key not in in_checkout for comm in key[1:]}
    return PerfFold(
        collapsed="\n".join(lines) + ("\n" if lines else ""),
        kept=tuple(sorted(kept)),
        # A name a kept process also had (a fork before its exec) is not named as left out.
        dropped=tuple(sorted(left_out - kept)),
        samples=sum(sum(c.values()) for c in stacks.values()),
    )


__all__ = ["PerfFold", "fold_perf_script"]
