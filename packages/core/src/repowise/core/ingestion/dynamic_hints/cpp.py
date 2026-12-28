"""Dynamic-hint extractor for C++ function pointers, dlopen/dlsym, and Qt
``QObject::connect`` signal/slot wiring.

Mirrors :mod:`.c` but on the C++ extensions in ``_CPP_EXTS`` below, and adds
the Qt connect-string idiom — ``QObject::connect(s,
SIGNAL(sig()), r, SLOT(slot()))`` — which wires a method into a runtime
dispatch table that the static call graph never sees.
"""

from __future__ import annotations

import re
from pathlib import Path

from ...code_origin import path_origin
from ..languages.specs.cpp import INCLUDE_FRAGMENT_EXTENSIONS
from .base import DynamicEdge, DynamicHintExtractor

# Ecosystem dirs on top of the shared prune set in _walk.PRUNED_DIRS.
_SKIP_DIRS = {"build", "out", "cmake-build-debug", "cmake-build-release", "_deps"}

# Include fragments are scanned too: a generated binding table pasted into a
# .inl is exactly where function-pointer and designated-initialiser wiring
# tends to live, which is the wiring this extractor exists to find.
_CPP_EXTS: tuple[str, ...] = (
    ".cc", ".cpp", ".cxx", ".c++", ".hh", ".hpp", ".hxx", ".h",
    *sorted(INCLUDE_FRAGMENT_EXTENSIONS),
)

# fp = some_function;  (function-pointer wiring — RHS must be a known
# function name to count as a function-pointer assignment).
_FN_PTR_ASSIGN_RE = re.compile(r"\b(\w+)\s*=\s*([a-zA-Z_]\w*)\s*;")

# Designated-initializer style: ``.callback = my_callback,``
_DESIG_INIT_RE = re.compile(r"\.\s*\w+\s*=\s*&?\s*([a-zA-Z_]\w*)\s*[,}]")

_DLSYM_RE = re.compile(r"dlsym\s*\(\s*\w+\s*,\s*[\"']([A-Za-z_]\w*)[\"']")
_DLOPEN_RE = re.compile(r"dlopen\s*\(\s*[\"']([^\"']+)[\"']")
_GETPROCADDR_RE = re.compile(r"GetProcAddress\s*\(\s*\w+\s*,\s*[\"']([A-Za-z_]\w*)[\"']")

# Qt old-style string connect: ``QObject::connect(sender, SIGNAL(sig()), recv, SLOT(slot()))``
_QT_CONNECT_STR_RE = re.compile(
    r"\bconnect\s*\([^,]+,\s*SIGNAL\s*\(\s*([A-Za-z_]\w*)\s*\([^)]*\)\s*\)\s*,"
    r"\s*[^,]+,\s*SLOT\s*\(\s*([A-Za-z_]\w*)\s*\([^)]*\)\s*\)"
)
# Qt new-style member-pointer connect: ``connect(s, &Sender::sig, r, &Recv::slot)``
_QT_CONNECT_PTR_RE = re.compile(
    r"\bconnect\s*\([^,]+,\s*&\s*[\w:]+::([A-Za-z_]\w*)\s*,"
    r"\s*[^,]+,\s*&\s*[\w:]+::([A-Za-z_]\w*)"
)

# Function/method definitions — best-effort, intentionally loose.
# Matches a top-level function or out-of-class method definition with a
# body. We capture the bare identifier as the function name; methods
# defined as ``ReturnType Class::method(...) { ... }`` also match
# (capture is ``method``).
_FUNC_DEF_RE = re.compile(
    r"^\s*(?:[\w:<>,\s\*&]+?\s+)?(?:[\w]+::)?([a-zA-Z_]\w*)\s*\([^;{}]*\)\s*"
    r"(?:const\s+)?(?:noexcept\s*(?:\([^)]*\))?\s*)?(?:override\s+)?"
    r"(?:->\s*[\w:<>,\s\*&]+\s+)?\{",
    re.MULTILINE,
)

# Statement / block delimiters. No component of _FUNC_DEF_RE can match
# across a ``;``, ``{`` or ``}``: the prefix class, the ``[^;{}]*`` arg
# span, the whitespace runs and the trailing-return class all exclude
# them. The one exception is the argument of ``noexcept(...)``.
_DELIM_RE = re.compile(r"[;{}]")

# The pieces :func:`_def_start` reads a definition by: what precedes a ``(``,
# the name it ends in, and what may stand between the parameters and the body.
_BEFORE_PAREN_RE = re.compile(r"(?<![\w:<>,\s*&])[\w:<>,\s*&]++\(")
_DEF_NAME_RE = re.compile(r"(?:\w+::)?[a-zA-Z_]\w*")
_AFTER_PARAMS_RE = re.compile(
    r"\)\s*(?:const\s+)?(?:noexcept\s*(?:\([^)]*\))?\s*)?(?:override\s+)?"
    r"(?:->\s*[\w:<>,\s\*&]+\s+)?\{"
)


def _def_start(text: str, pos: int, end: int) -> int | None:
    """Where the ``_FUNC_DEF_RE`` match that ends at the ``{`` before *end* starts.

    *pos* is where the delimiter before that brace ends. Searching with the
    pattern itself rereads the text up to the brace from every ``name(``, and
    in a header of macros that can be 100k characters. The parameters can only
    close at the last ``)``, or at the one before it when ``noexcept(...)``
    stands between, so the heads in front of those two are read once.
    """
    last = text.rfind(")", pos, end)
    if last == -1:
        return None
    for close in (text.rfind(")", 0, last), last):
        after = _AFTER_PARAMS_RE.match(text, close, end) if close != -1 else None
        if after is None or after.end() != end:
            continue
        # Before *pos* only when the ``noexcept`` argument holds a delimiter.
        since = pos if close >= pos else 1 + max(text.rfind(d, 0, close) for d in ";{}")
        start = _head_start(text, since, close)
        if start is not None:
            return start
    return None


def _head_start(text: str, pos: int, close: int) -> int | None:
    """The line start of the first ``type name(`` in ``text[pos:close]``."""
    for m in _BEFORE_PAREN_RE.finditer(text, pos, close):
        head = text[m.start() : m.end() - 1].rstrip()
        words = head.rsplit(None, 1)
        if not words or not _DEF_NAME_RE.fullmatch(words[-1]):
            continue
        # ``^`` holds where the text begins and after a line break.
        line = 0 if m.start() == 0 else head.find("\n") + 1
        if (line or m.start() == 0) and line <= len(head) - len(words[-1]):
            return m.start() + line
    return None


def _iter_func_defs(text: str):
    """Yield the ``_FUNC_DEF_RE.finditer(text)`` matches, brace by brace.

    Every match ends at a ``{``, and at most one ends at each. :func:`_def_start`
    finds where it starts, and the pattern is matched only there, against the
    full string so ``^`` keeps its meaning.
    """
    pos = 0
    for dm in _DELIM_RE.finditer(text):
        end = dm.end()
        if dm.group() == "{":
            start = _def_start(text, pos, end)
            if start is not None and (m := _FUNC_DEF_RE.match(text, start, end)):
                yield m
        pos = end


# Kinds that name a function by ordinary lookup, so a definition in the
# referencing file wins. dlsym / GetProcAddress name an exported symbol of a
# loaded library and Qt slots a member of the receiver's class: not these.
_NAME_LOOKUP_KINDS = frozenset({"fn_ptr", "desig_init"})

_HEADER_EXTS = frozenset({".h", ".hh", ".hpp", ".hxx", *INCLUDE_FRAGMENT_EXTENSIONS})
_STATIC_RE = re.compile(r"\s*(?:inline\s+|constexpr\s+)*static\b")


def _internal_linkage(definition: str, rel: str) -> bool:
    """A ``static`` definition in a source file (not a header or include
    fragment) no other file can reach: a free function with internal linkage,
    or a static member of a class declared in that source file.

    Ceiling: anonymous-namespace functions also have internal linkage and
    still read as reachable; spotting them needs the enclosing scope.
    """
    return Path(rel).suffix.lower() not in _HEADER_EXTS and bool(_STATIC_RE.match(definition))


def _scan_source(text: str, rel: str) -> list:
    """What one file contributes, as ``[defs, calls, dlopens]``.

    *defs* is ``[name, external]`` per definition in order, external when
    another file could name it. *calls* is ``[kind, name]`` per runtime
    reference in the order the join visits them, a repeat dropped: the join
    remembers what it emitted per target and kind, so a repeat adds nothing.
    *dlopens* is each loaded library in order.
    """
    defs = [
        [m.group(1), not _internal_linkage(m.group(0), rel)] for m in _iter_func_defs(text)
    ]
    calls: list[list[str]] = []
    seen: set[tuple[str, str]] = set()

    def _call(kind: str, name: str) -> None:
        if (kind, name) not in seen:
            seen.add((kind, name))
            calls.append([kind, name])

    for m in _FN_PTR_ASSIGN_RE.finditer(text):
        _call("fn_ptr", m.group(2))
    for m in _DESIG_INIT_RE.finditer(text):
        _call("desig_init", m.group(1))
    for m in _DLSYM_RE.finditer(text):
        _call("dlsym", m.group(1))
    for m in _GETPROCADDR_RE.finditer(text):
        _call("getprocaddress", m.group(1))
    for m in _QT_CONNECT_STR_RE.finditer(text):
        _call("qt_signal", m.group(1))
        _call("qt_slot", m.group(2))
    for m in _QT_CONNECT_PTR_RE.finditer(text):
        _call("qt_signal", m.group(1))
        _call("qt_slot", m.group(2))
    dlopens = [m.group(1) for m in _DLOPEN_RE.finditer(text)]
    return [defs, calls, dlopens]


class CppDynamicHints(DynamicHintExtractor):
    """Discover C++ function-pointer assignments, dlopen/dlsym, Qt connect."""

    name = "cpp"

    def extract(self, repo_root: Path) -> list[DynamicEdge]:
        edges: list[DynamicEdge] = []

        func_to_files: dict[str, list[str]] = {}
        local_to: dict[str, set[str]] = {}
        sources: list[tuple[str, list]] = []
        repo_root_resolved = repo_root.resolve()
        for ext in _CPP_EXTS:
            for src in self._rglob(repo_root, f"*{ext}"):
                try:
                    rel_path = src.resolve().relative_to(repo_root_resolved)
                except ValueError:
                    continue
                if any(part in _SKIP_DIRS for part in rel_path.parts) or (
                    path_origin(rel_path.as_posix()) == "vendored"
                ):
                    continue
                try:
                    text = src.read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    continue
                rel = rel_path.as_posix()
                scanned = self._scan(rel, text, _scan_source)
                sources.append((rel, scanned))
                for name, external in scanned[0]:
                    local_to.setdefault(name, set()).add(rel)
                    if external:
                        func_to_files.setdefault(name, []).append(rel)

        for rel, (_defs, calls, dlopens) in sources:
            seen: set[tuple[str, str]] = set()
            for kind, name in calls:
                if kind in _NAME_LOOKUP_KINDS and rel in local_to.get(name, ()):
                    # The file defines the name itself: ordinary lookup binds
                    # the reference there, never to a same-named function in
                    # another translation unit.
                    continue
                for target in func_to_files.get(name, ()):
                    key = (target, kind)
                    if key in seen or target == rel:
                        continue
                    seen.add(key)
                    edges.append(DynamicEdge(
                        source=rel, target=target,
                        edge_type="dynamic_uses",
                        hint_source=f"{self.name}:{kind}",
                    ))

            for library in dlopens:
                edges.append(DynamicEdge(
                    source=rel,
                    target=f"external:dlopen:{library}",
                    edge_type="dynamic_imports",
                    hint_source=f"{self.name}:dlopen",
                ))

        return edges
