"""Stack-trace frames pasted into a question, and the repo files they name.

:func:`parse_trace` and :func:`map_to_repo_paths` serve pasted traces: frames
deduped, runtime frames dropped, matched to repo files by path suffix.
:func:`parse_frames` only parses (an error reader's ``exception.stacktrace``):
it keeps every frame in order, with columns and the exception chain, and its
frames are joined by :mod:`repowise.core.frame_resolver`, never by suffix.

Stdlib only. Reads Python, JS/TS, Java/Kotlin, Go, Rust and C# traces.
Frames from the language runtime are dropped; frames from installed
dependencies (site-packages, node_modules, the Go module cache, the cargo
registry) are kept behind the user's frames, keyed on their package-relative
path, so a trace through an installed copy of this repo still lands on it.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from functools import lru_cache
from typing import NamedTuple


class Frame(NamedTuple):
    path: str  # forward slashes; a package-derived path or a bare file name
    line: int
    function: str | None
    vendored: bool = False


_PY_RE = re.compile(r'File "([^"]+)", line (\d+)(?:, in ([^\s]+))?')
# JS/TS ``at f (path:l:c)`` / ``at path:l:c``; Rust ``at path.rs:l:c``.
_AT_COL_RE = re.compile(r"^\s*at (?:(.+?) \()?(\S+?):(\d+):(\d+)\)?\s*$")
_JAVA_RE = re.compile(r"^\s*at (?:[\w.@-]+/+)?([\w.$<>]+)\(([\w$]+\.(?:java|kt|kts|scala|groovy)):(\d+)\)")
_CS_RE = re.compile(r"^\s*at (.+?)\(.*?\) in (.+?):line (\d+)\s*$")
_GO_FILE_RE = re.compile(r"^\s+(\S+\.go):(\d+)(?: \+0x[0-9a-f]+)?\s*$")
_RUST_FUNC_RE = re.compile(r"^\s*\d+:\s+(?:0x[0-9a-f]+ - )?(\S+)\s*$")
_RUST_PANIC_RE = re.compile(r"panicked at (?:'.*?', )?([^\s:'][^\s:]*\.rs):(\d+):\d+")

_JVM_RUNTIME = ("java.", "javax.", "jdk.", "sun.", "com.sun.", "kotlin.", "kotlinx.", "scala.")
_DOTNET_RUNTIME = ("System.", "Microsoft.")

# Installed dependency roots: the path after the match is package-relative.
_VENDORED_RES = (
    re.compile(r"(?:^|/)(?:site|dist)-packages/(.+)$"),
    re.compile(r"(?:^|/)node_modules/(.+)$"),
    re.compile(r"(?:^|/)pkg/mod/([^@]+)@[^/]+/(.+)$"),  # module path kept, version dropped
    re.compile(r"(?:^|/)\.cargo/registry/src/[^/]+/[^/]+/(.+)$"),
    re.compile(r"(?:^|/)\.cargo/git/checkouts/[^/]+/[^/]+/(.+)$"),
)
_RUNTIME_RES = (
    re.compile(r"^<.*>$"),  # <frozen importlib._bootstrap>, <string>, <anonymous>
    re.compile(r"(?:^|/)lib/python\d[\d.]*/(?!.*(?:site|dist)-packages/)", re.IGNORECASE),
    re.compile(r"(?:^|/)python\d*/lib/(?!.*(?:site|dist)-packages/)", re.IGNORECASE),
    re.compile(r"^(?:node:|internal/|native\b)"),
    re.compile(r"(?:^|/)(?:go|libexec)/src/[^./]+/"),  # GOROOT: no dot in the package root
    re.compile(r"^/rustc/|(?:^|/)\.rustup/"),
)


def _classify(path: str) -> tuple[str, bool] | None:
    """``(path, vendored)`` for a frame worth keeping, ``None`` for runtime."""
    p = path.replace("\\", "/").removeprefix("file://").removeprefix("./")
    if any(r.search(p) for r in _RUNTIME_RES):
        return None
    for r in _VENDORED_RES:
        m = r.search(p)
        if m:
            return "/".join(m.groups()), True
    return p, False


def is_library_location(path: str = "", function: str = "") -> bool:
    """Whether a printed frame runs the language runtime or an installed
    dependency, by its file (a standard library root, ``site-packages``,
    ``node_modules``, the Go module cache, the cargo registry) or, with no file,
    by a JDK or .NET class name. What an error frame with no in-app flag is judged by
    before any join; anything else may be the application's."""
    if function.startswith((*_JVM_RUNTIME, *_DOTNET_RUNTIME)):
        return True
    kept = _classify(path) if path else ("", False)
    return kept is None or kept[1]


def _java_path(qualified: str, file_name: str) -> str:
    """``io.javalin.Javalin.start`` + ``Javalin.java`` -> ``io/javalin/Javalin.java``."""
    package = []
    for part in qualified.split(".")[:-1]:
        if part[:1].isupper():
            break
        package.append(part)
    return "/".join([*package, file_name])


def _go_function(line: str) -> str | None:
    """``pkg.(*T).m(0xc0, {0x1})`` -> ``pkg.(*T).m``; the line above a Go file line."""
    s = re.sub(r" in goroutine \d+$", "", line.strip()).removeprefix("created by ")
    if s.endswith(")"):
        s = s[: s.rfind("(")]
    return s if s and " " not in s else None


def _python(lines: list[str]) -> list[Frame]:
    frames = [
        Frame(m.group(1), int(m.group(2)), m.group(3))
        for line in lines
        if (m := _PY_RE.search(line))
    ]
    return frames[::-1]  # printed outermost first


def _innermost_first(lines: list[str]) -> list[Frame]:
    """JS/TS, Rust, Java/Kotlin, C# and Go: printed innermost first."""
    frames: list[Frame] = []
    for i, line in enumerate(lines):
        prev = lines[i - 1] if i else ""
        if m := _CS_RE.match(line):
            fn = m.group(1).strip()
            if not fn.startswith(_DOTNET_RUNTIME):
                frames.append(Frame(m.group(2), int(m.group(3)), fn))
        elif m := _JAVA_RE.match(line):
            fn = m.group(1)
            if not fn.startswith(_JVM_RUNTIME):
                frames.append(Frame(_java_path(fn, m.group(2)), int(m.group(3)), fn))
        elif m := _AT_COL_RE.match(line):
            fn = m.group(1)
            if fn is None and (rm := _RUST_FUNC_RE.match(prev)):
                fn = rm.group(1)
            frames.append(Frame(m.group(2), int(m.group(3)), fn))
        elif m := _GO_FILE_RE.match(line):
            frames.append(Frame(m.group(1), int(m.group(2)), _go_function(prev)))
        elif m := _RUST_PANIC_RE.search(line):
            frames.append(Frame(m.group(1), int(m.group(2)), None))
    return frames


# Input bounds: a pasted log can be huge, and only its head carries the trace.
_MAX_CHARS = 20_000
_MAX_LINE = 500
_MAX_USER_FRAMES = 40
_MAX_VENDORED_FRAMES = 20


def parse_trace(text: str) -> list[Frame]:
    """Frames in ``text``, innermost first: the user's frames, then installed
    dependencies'. Unique per ``(path, line, function)``; runtime frames dropped.

    Reads the first ``_MAX_CHARS`` only, blanks lines over ``_MAX_LINE`` before
    any regex sees them, and keeps at most 40 user and 20 dependency frames.
    """
    lines = ["" if len(line) > _MAX_LINE else line for line in text[:_MAX_CHARS].splitlines()]
    user: list[Frame] = []
    vendored: list[Frame] = []
    seen: set[tuple[str, int, str | None]] = set()
    for frame in (*_python(lines), *_innermost_first(lines)):
        kept = _classify(frame.path)
        if kept is None:
            continue
        path, is_vendored = kept
        key = (path, frame.line, frame.function)
        if key in seen:
            continue
        seen.add(key)
        (vendored if is_vendored else user).append(Frame(path, frame.line, frame.function, is_vendored))
    return user[:_MAX_USER_FRAMES] + vendored[:_MAX_VENDORED_FRAMES]


class TraceFrame(NamedTuple):
    """One printed frame, kept as printed: :func:`parse_frames`' unit."""

    path: str  # as printed; "" for a frame that names no file (``Native Method``)
    line: int | None
    column: int | None
    function: str | None
    chain: int  # 0 the exception reported, 1 its cause, ...


# Anchored, unlike parse_trace's search: an exception message printed after a
# traceback must not add a block or a frame (``ValueError: File "/a.py", line 2``).
_PY_HEAD_RE = re.compile(r"^\s*Traceback \(most recent call last\):\s*$")
_PY_FRAME_RE = re.compile(r'^\s+File "([^"]+)", line (\d+)(?:, in ([^\s]+))?\s*$')
# A frame inside a Python exception group's member (``  | File ...``): a tree, not a chain.
_PY_GROUP_LINE_RE = re.compile(r"^\s*\|")
# JVM ``at pkg.Cls.m(File.java:12)``, ``(Native Method)``, ``(Unknown Source)``.
_JVM_AT_RE = re.compile(
    r"^\s*at (?:[\w.@-]+/+)?([\w.$<>]+)\("
    r"(?:([\w$.-]+\.(?:java|kt|kts|scala|groovy|clj))(?::(\d+))?|Native Method|Unknown Source)\)\s*$"
)
# .NET ``at Ns.Type.Method(args)`` with no ``in path:line N`` (no symbols shipped).
_CS_BARE_RE = re.compile(r"^\s*at ([\w.`<>|$]+(?:\[[^\]]*\])?)\(.*\)\s*$")
_CS_INNER = " ---> "
_CS_INNER_END = "--- End of inner exception stack trace ---"
_GO_GOROUTINE_RE = re.compile(r"^goroutine \d+ \[")


def parse_frames(text: str) -> list[TraceFrame]:
    """Every frame printed in *text*, in order, with columns and the exception chain kept.

    For a trace a runtime wrote for one error (OpenTelemetry's
    ``exception.stacktrace``): nothing is dropped, merged or matched to a
    file here. Frames come leaf first within each exception, the exception
    reported first (``chain`` 0), then its cause (1), and so on: Python's
    ``The above exception ...`` blocks, JVM ``Caused by:``, .NET inner
    exceptions (`` ---> ``). A JVM ``Suppressed:`` block, a Python exception
    group's members and every goroutine after the first are not the chain and
    are not read. Same input bounds as :func:`parse_trace`.
    """
    lines = ["" if len(line) > _MAX_LINE else line for line in text[:_MAX_CHARS].splitlines()]
    if any(_PY_HEAD_RE.match(line) for line in lines):
        return _python_chain(lines)
    frames = _printed_innermost(lines)
    return sorted(frames, key=lambda f: f.chain)  # stable: printed order kept within a chain


def _python_chain(lines: list[str]) -> list[TraceFrame]:
    """Python prints each chained traceback outermost call first, the reported one last."""
    blocks: list[list[tuple[str, int, str | None]]] = []
    for line in lines:
        if _PY_GROUP_LINE_RE.match(line):
            continue
        if _PY_HEAD_RE.match(line):
            blocks.append([])
        elif blocks and (m := _PY_FRAME_RE.match(line)):
            blocks[-1].append((m.group(1), int(m.group(2)), m.group(3)))
    return [
        TraceFrame(path, line, None, fn, chain)
        for chain, block in enumerate(reversed(blocks))
        for path, line, fn in reversed(block)
    ]


def _printed_innermost(lines: list[str]) -> list[TraceFrame]:
    """JVM, .NET, JS/TS, Go and Rust: printed innermost first, by exception."""
    frames: list[TraceFrame] = []
    chain, suppressed, goroutines = 0, False, 0
    for i, line in enumerate(lines):
        if _GO_GOROUTINE_RE.match(line):
            goroutines += 1
            if goroutines > 1:
                break  # another goroutine's stack, not the one that failed
            continue
        marker = _chain_marker(line, chain, bool(frames))
        if marker is not None:
            chain, suppressed = marker
            continue
        if line.lstrip().startswith("Suppressed:"):
            suppressed = True
            continue
        frame = None if suppressed else _printed_frame(line, lines[i - 1] if i else "", chain)
        if frame is not None:
            frames.append(frame)
    return frames


def _chain_marker(line: str, chain: int, seen_frames: bool) -> tuple[int, bool] | None:
    """The chain index (and a reset suppressed flag) after a line that moves it; None otherwise."""
    if not seen_frames and _CS_INNER in line:
        return line.count(_CS_INNER), False  # .NET prints the innermost exception's frames first
    if _CS_INNER_END in line:
        return max(0, chain - 1), False
    if line.startswith("Caused by:"):
        return chain + 1, False
    return None


def _printed_frame(line: str, prev: str, chain: int) -> TraceFrame | None:
    if m := _CS_RE.match(line):
        return TraceFrame(m.group(2), int(m.group(3)), None, m.group(1).strip(), chain)
    if m := _JVM_AT_RE.match(line):
        number = m.group(3)
        return TraceFrame(
            m.group(2) or "", int(number) if number else None, None, m.group(1), chain
        )
    if m := _AT_COL_RE.match(line):
        fn = m.group(1)
        if fn is None and (rm := _RUST_FUNC_RE.match(prev)):
            fn = rm.group(1)
        return TraceFrame(m.group(2), int(m.group(3)), int(m.group(4)), fn, chain)
    if m := _CS_BARE_RE.match(line):
        return TraceFrame("", None, None, m.group(1), chain)
    if m := _GO_FILE_RE.match(line):
        return TraceFrame(m.group(1), int(m.group(2)), None, _go_function(prev), chain)
    return None


def frame_basenames(frames: Iterable[Frame]) -> set[str]:
    return {f.path.rsplit("/", 1)[-1] for f in frames}


# A file name more repo files share than this names none of them.
_MAX_AMBIGUOUS = 3


def _segment_suffix(longer: str, shorter: str) -> bool:
    return longer == shorter or longer.endswith("/" + shorter)


def _normalize(paths: Iterable[str]) -> tuple[str, ...]:
    return tuple(sorted({p.replace("\\", "/") for p in paths}))


@lru_cache(maxsize=4)
def _normalized(paths: frozenset[str]) -> tuple[str, ...]:
    """A frozen file set normalized once, not per call (its hash is cached too)."""
    return _normalize(paths)


def map_to_repo_paths(frames: Iterable[Frame], indexed_paths: Iterable[str]) -> list[str]:
    """Repo files the frames name, in frame order, deduped.

    A frame matches an indexed path when either is a ``/``-bounded suffix of
    the other: an absolute frame ends with the repo path, a relative or
    package-derived one is the tail of it. A frame matching more than
    ``_MAX_AMBIGUOUS`` files is dropped. Vendored frames never match on a bare
    file name, which would only say some installed package has that file.
    """
    indexed = (
        _normalized(indexed_paths)
        if isinstance(indexed_paths, frozenset)
        else _normalize(indexed_paths)
    )
    out: list[str] = []
    for frame in frames:
        if frame.vendored and "/" not in frame.path:
            continue
        hits = [p for p in indexed if _segment_suffix(frame.path, p) or _segment_suffix(p, frame.path)]
        if len(hits) > _MAX_AMBIGUOUS:
            continue
        out.extend(h for h in hits if h not in out)
    return out
