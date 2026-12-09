"""Go build constraints: when a file compiles, and whether two files can compile together.

A Go file is part of a build when its ``//go:build`` expression (or, with no
such line, the AND of its legacy ``// +build`` lines) holds and its name's
``_GOOS``/``_GOARCH`` suffix matches, as ``go/build`` decides. Two files can
meet in one build when the AND of their constraints is satisfiable, which is
decided here by trying every assignment: one GOOS, one GOARCH, and true or
false for every other tag named. ``go1.N`` release tags are kept monotone
(``go1.21`` implies ``go1.20``).

The constraint lines themselves are found by
``resolvers.go_workspace._scan_go_file``; this module only parses them.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from functools import cache
from itertools import product
from pathlib import PurePosixPath

# go/build's syslist: names a ``_GOOS`` / ``_GOARCH`` file suffix is read as.
KNOWN_OS = (
    "aix", "android", "darwin", "dragonfly", "freebsd", "hurd", "illumos", "ios", "js",
    "linux", "nacl", "netbsd", "openbsd", "plan9", "solaris", "wasip1", "windows", "zos",
)  # fmt: skip
KNOWN_ARCH = (
    "386", "amd64", "amd64p32", "arm", "armbe", "arm64", "arm64be", "loong64", "mips",
    "mipsle", "mips64", "mips64le", "mips64p32", "mips64p32le", "ppc", "ppc64", "ppc64le",
    "riscv", "riscv64", "s390", "s390x", "sparc", "sparc64", "wasm",
)  # fmt: skip
UNIX_OS = frozenset(
    ("aix", "android", "darwin", "dragonfly", "freebsd", "hurd", "illumos", "ios", "linux",
     "netbsd", "openbsd", "solaris")
)  # fmt: skip
# GOOS values that also satisfy another OS's tag (go/build ``matchTag``).
_OS_ALSO = {"android": "linux", "ios": "darwin", "illumos": "solaris"}

# An expression: True, a tag name, or ("!", e) / ("&&", a, b) / ("||", a, b).
Expr = bool | str | tuple

_TOKEN = re.compile(r"\s*(?:(&&|\|\||[!()])|([A-Za-z0-9_.]+))")
_GO_VERSION = re.compile(r"go1\.(\d{1,6})$")
# GOOS values whose only GOARCH is wasm, and the reverse.
_WASM_OS = frozenset(("js", "wasip1"))
# The architectures each port-restricted GOOS builds for (``go tool dist list``);
# an OS absent here builds for any non-wasm architecture.
_PORTS = {
    "aix": ("ppc64",),
    "hurd": ("386", "amd64", "arm64"),
    "linux": (
        "386",
        "amd64",
        "arm",
        "arm64",
        "loong64",
        "mips",
        "mipsle",
        "mips64",
        "mips64le",
        "ppc64",
        "ppc64le",
        "riscv64",
        "s390x",
    ),
    "nacl": ("386", "amd64p32", "arm"),
    "android": ("386", "amd64", "arm", "arm64"),
    "darwin": ("amd64", "arm64"),
    "dragonfly": ("amd64",),
    "freebsd": ("386", "amd64", "arm", "arm64", "riscv64"),
    "illumos": ("amd64",),
    "ios": ("amd64", "arm64"),
    "js": ("wasm",),
    "netbsd": ("386", "amd64", "arm", "arm64"),
    "openbsd": ("386", "amd64", "arm", "arm64", "ppc64", "riscv64"),
    "plan9": ("386", "amd64", "arm"),
    "solaris": ("amd64",),
    "wasip1": ("wasm",),
    "windows": ("386", "amd64", "arm64"),
    "zos": ("s390x",),
}
# ``amd64.v2``, ``arm.6``: an architecture feature level, which is not modelled.
_ARCH_LEVEL = re.compile(rf"(?:{'|'.join(KNOWN_ARCH)})\.")
# The systems cgo builds on; elsewhere the ``cgo`` tag is never set.
_CGO_OS = frozenset(
    ("aix", "android", "darwin", "dragonfly", "freebsd", "illumos", "ios", "linux",
     "netbsd", "openbsd", "solaris", "windows")
)  # fmt: skip
# Longer expressions are read as unknown, which keeps every walk shallow.
_MAX_TERMS = 128
# More free tags than this is not worth 2**n tries; the pair reads as unproven.
_MAX_FREE_TAGS = 10


class ConstraintError(ValueError):
    """A constraint line that is not valid Go."""


def _parse_go_build(text: str) -> Expr:
    """Parse the expression after ``//go:build``."""
    tokens: list[str] = []
    pos = 0
    text = text.strip()
    while pos < len(text):
        match = _TOKEN.match(text, pos)
        if match is None or match.end() == pos:
            raise ConstraintError(text)
        tokens.append(match.group(1) or match.group(2))
        if len(tokens) > _MAX_TERMS:
            raise ConstraintError(text)
        pos = match.end()
        while pos < len(text) and text[pos].isspace():
            pos += 1
    at = 0

    def peek() -> str | None:
        return tokens[at] if at < len(tokens) else None

    def take() -> str:
        nonlocal at
        if at >= len(tokens):
            raise ConstraintError(text)
        at += 1
        return tokens[at - 1]

    def or_expr() -> Expr:
        left = and_expr()
        while peek() == "||":
            take()
            left = ("||", left, and_expr())
        return left

    def and_expr() -> Expr:
        left = not_expr()
        while peek() == "&&":
            take()
            left = ("&&", left, not_expr())
        return left

    def not_expr() -> Expr:
        token = take()
        if token == "!":
            return ("!", not_expr())
        if token == "(":
            inner = or_expr()
            if take() != ")":
                raise ConstraintError(text)
            return inner
        if token in ("&&", "||", ")"):
            raise ConstraintError(text)
        return token

    try:
        expr = or_expr()
    except RecursionError:
        raise ConstraintError(text) from None
    if at != len(tokens):
        raise ConstraintError(text)
    return expr


def _parse_plus_build(text: str) -> Expr:
    """Parse one legacy ``// +build`` line: space = OR, comma = AND, ``!`` = NOT."""
    options: list[Expr] = []
    for option in text.split():
        terms: list[Expr] = []
        for term in option.split(","):
            negated = term.startswith("!")
            name = term[1:] if negated else term
            if not name or not re.fullmatch(r"[A-Za-z0-9_.]+", name):
                raise ConstraintError(text)
            terms.append(("!", name) if negated else name)
        options.append(_join("&&", terms))
    if not options:
        raise ConstraintError(text)
    return _join("||", options)


def _join(op: str, parts: list[Expr]) -> Expr:
    expr = parts[0]
    for part in parts[1:]:
        expr = (op, expr, part)
    return expr


def lines_expr(lines: tuple[str, ...]) -> Expr:
    """The constraint *lines* (as ``_scan_go_file`` keeps them) state.

    ``//go:build`` wins over ``// +build`` lines, as in Go 1.17 and later.
    Raises :class:`ConstraintError` for a line Go would reject.
    """
    go_build = [line for line in lines if line.startswith("//go:build")]
    if go_build:
        return _parse_go_build(go_build[0][len("//go:build") :])
    plus = [line.split("+build", 1)[1] for line in lines if "+build" in line]
    if sum(len(re.findall(r"[^\s,]+", p)) for p in plus) > _MAX_TERMS:
        raise ConstraintError(" ".join(plus))
    return _join("&&", [_parse_plus_build(p) for p in plus]) if plus else True


def file_name_expr(path: str) -> Expr:
    """The constraint a file's ``_GOOS`` / ``_GOARCH`` / ``_test`` name suffix states."""
    name = PurePosixPath(path).name
    # go/build reads the name up to its first dot.
    name = name[: name.find(".")] if "." in name else name
    cut = name.find("_")
    if cut < 0:
        return True
    parts = name[cut:].split("_")
    if parts[-1] == "test":
        parts = parts[:-1]
    if len(parts) >= 2 and parts[-2] in KNOWN_OS and parts[-1] in KNOWN_ARCH:
        return ("&&", parts[-2], parts[-1])
    if parts and (parts[-1] in KNOWN_OS or parts[-1] in KNOWN_ARCH):
        return parts[-1]
    return True


def file_expr(path: str, lines: tuple[str, ...]) -> Expr:
    """A file's whole constraint: its name suffix AND its constraint lines."""
    named, written = file_name_expr(path), lines_expr(lines)
    if named is True:
        return written
    return named if written is True else ("&&", named, written)


def render(expr: Expr) -> str:
    """*expr* in ``//go:build`` syntax, for notes."""
    if expr is True:
        return "(none)"
    if isinstance(expr, str):
        return expr
    if expr[0] == "!":
        inner = render(expr[1])
        return f"!{inner}" if isinstance(expr[1], str) else f"!({inner})"
    op, left, right = expr

    def side(e: Expr) -> str:
        text = render(e)
        return f"({text})" if isinstance(e, tuple) and e[0] not in ("!", op) else text

    return f"{side(left)} {op} {side(right)}"


def _tags(expr: Expr, into: set[str]) -> set[str]:
    if isinstance(expr, str):
        into.add(expr)
    elif isinstance(expr, tuple):
        for part in expr[1:]:
            _tags(part, into)
    return into


def _holds(expr: Expr, goos: str, goarch: str, on: frozenset[str]) -> bool:
    if expr is True:
        return True
    if isinstance(expr, str):
        if expr in KNOWN_OS:
            return expr == goos or _OS_ALSO.get(goos) == expr
        if expr in KNOWN_ARCH:
            return expr == goarch
        if expr == "unix":
            return goos in UNIX_OS
        return expr in on
    op = expr[0]
    if op == "!":
        return not _holds(expr[1], goos, goarch, on)
    if op == "&&":
        return _holds(expr[1], goos, goarch, on) and _holds(expr[2], goos, goarch, on)
    return _holds(expr[1], goos, goarch, on) or _holds(expr[2], goos, goarch, on)


def _monotone(on: frozenset[str], versions: list[tuple[int, str]]) -> bool:
    """``go1.N`` set implies every lower release tag set: once one is off, no higher one is on."""
    lower_off = False
    for _minor, tag in sorted(versions):
        if tag not in on:
            lower_off = True
        elif lower_off:
            return False
    return True


@cache
def satisfiable(expr: Expr) -> bool | None:
    """Can *expr* hold in some build? None when it names too many free tags to try.

    The ``ignore`` tag, Go's convention for a file no build includes, is never set.
    """
    tags = _tags(expr, set())
    if any(_ARCH_LEVEL.match(t) for t in tags):
        return None  # an architecture feature level (amd64.v2) is not modelled
    free = sorted(
        t for t in tags if t not in KNOWN_OS and t not in KNOWN_ARCH and t not in ("unix", "ignore")
    )
    if len(free) > _MAX_FREE_TAGS:
        return None
    targets = [
        (goos, goarch)
        for goos in KNOWN_OS
        for goarch in _arch_domain(goos, [a for a in KNOWN_ARCH if a in tags])
    ]
    return any(
        _holds(expr, goos, goarch, on)
        for on in _tag_settings(free)
        for goos, goarch in targets
        if goos in _CGO_OS or "cgo" not in on
    )


def _tag_settings(free: list[str]) -> Iterator[frozenset[str]]:
    """Every set of *free* tags a build can turn on, ``go1.N`` kept cumulative."""
    versions = [(int(m.group(1)), t) for t in free if (m := _GO_VERSION.match(t))]
    for bits in product((False, True), repeat=len(free)):
        on = frozenset(t for t, bit in zip(free, bits, strict=True) if bit)
        if not versions or _monotone(on, versions):
            yield on


def _arch_domain(goos: str, named: list[str]) -> list[str]:
    """The named architectures *goos* builds for, plus one unnamed one standing for the rest."""
    ports = _PORTS.get(goos) or tuple(a for a in KNOWN_ARCH if a != "wasm")
    domain = [a for a in named if a in ports]
    spare = next((a for a in ports if a not in named), None)
    return [*domain, spare] if spare is not None else domain


def compatible(left: Expr, right: Expr) -> bool | None:
    """Can a file constrained by *left* and one constrained by *right* build together?"""
    if left is True:
        return satisfiable(right)
    if right is True:
        return satisfiable(left)
    return satisfiable(("&&", left, right))


def source_expr(path: str, text: str) -> Expr:
    """The whole constraint of the Go file at *path* whose source is *text*."""
    from ..resolvers.go_workspace import _scan_go_file

    return file_expr(path, _scan_go_file(text)[2])
