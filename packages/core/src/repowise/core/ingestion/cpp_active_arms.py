"""Pick the ``#define`` arm of a multi-arm C/C++ macro that its build compiles.

A function-like macro written once per ``#if`` arm (an assert that checks in
debug and expands to nothing in release) keeps one symbol: the parser keeps one
arm and drops the others (``lang_helpers.preproc_twins``). A compiler reads the
arm the build's flags select, so with a compilation database the parser keeps
that arm instead of the first live one, when exactly one arm's conditions are
true and every other arm's false. Anything undecided keeps the first live arm.

The choice is made at parse time from :class:`MacroFacts`, a small repo-level
set computed before parsing (:func:`compute_macro_facts`): the flags every
database entry agrees on, plus the ``#define`` conditions of the switch names
those arms test, followed a few levels. A parse is then a pure function of the
file's bytes and the facts; the parse cache keys a multi-arm file on both
(``MacroFacts.digest``), so a facts change re-parses exactly those files and
every later reader (graph, wiki rows, an incremental patch, a resumed run) sees
one answer.

What decides a name:

- a ``-DNAME[=value]`` or ``-UNAME`` that every database entry sets alike
  (MSVC ``/D`` and ``/U`` too);
- a name no entry sets and the repo never ``#define``s is undefined (value 0);
- a name no entry sets whose every in-repo ``#define`` sits under conditions
  that are false is undefined too, followed a few levels deep;
- a macro's own name reads as undefined around its own arms (the
  ``#ifndef X`` default-definition idiom) unless the flags set it.

Never decided: a name starting with ``_`` (compiler and platform macros), a name
the entries set differently, a function-like macro or ``__has_include`` inside
an ``#if``, arithmetic.

Ceiling: one arm per macro for the whole repo, because the graph keeps one node
per macro; translation units that disagree on a deciding flag keep today's arm.
"""

from __future__ import annotations

import hashlib
import os
import re
from collections import Counter, defaultdict
from collections.abc import Collection, Iterable
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path, PurePosixPath

import networkx as nx

from repowise.core.config_text import load_json

from .models import Symbol
from .resolvers.compile_commands import entry_tokens, macro_settings_from_tokens

# One literal of an arm's condition: the ``#if`` expression and whether the arm
# sits on its false side (``#ifndef``, or an earlier arm of an ``#elif``/``#else``).
_Literal = tuple[str, bool]

_DIRECTIVE = re.compile(r"^[ \t]*#[ \t]*(\w+)(.*)$", re.DOTALL)
_DEFINE = re.compile(r"^[ \t]*#[ \t]*define[ \t]+([A-Za-z_]\w*)")
_BLOCK_COMMENT = re.compile(r"/\*.*?\*/", re.DOTALL)
_LINE_COMMENT = re.compile(r"//.*$", re.MULTILINE)
_TOKEN = re.compile(
    r"\s*(defined\b|0[xX][0-9a-fA-F]+[uUlL]*|\d+[uUlL]*|[A-Za-z_]\w*"
    r"|&&|\|\||==|!=|<=|>=|[!()<>])"
)
# Build-switch names a compiler takes only from its flags or the code itself.
_FLAG_ONLY_NAMES = frozenset({"NDEBUG"})
_SCANNED_LANGUAGES = frozenset({"c", "cpp", "objectivec"})
_INT_SUFFIX = re.compile(r"[uUlL]+$")
# How deep a name's own ``#define`` conditions are followed before giving up.
_MAX_DEPTH = 3


@dataclass(frozen=True)
class _Define:
    path: str
    line: int
    condition: tuple[_Literal, ...]


@dataclass
class _Group:
    literals: list[_Literal] = field(default_factory=list)  # the arms so far, as their heads
    current: tuple[_Literal, ...] = ()
    guard: bool = False


def define_conditions(path: str, text: str) -> list[tuple[str, _Define]]:
    """Every ``#define`` in *text* with the ``#if`` conditions it sits under."""
    logical = _logical_lines(text)
    lines = [line for _, line in logical]
    stack: list[_Group] = []
    found: list[tuple[str, _Define]] = []
    for index, (number, raw) in enumerate(logical):
        match = _DIRECTIVE.match(raw)
        if match is None:
            continue
        directive, rest = match.group(1), " ".join(match.group(2).split())
        if directive in ("if", "ifdef", "ifndef"):
            head = _head(directive, rest)
            group = _Group(literals=[head], current=(head,))
            group.guard = directive == "ifndef" and not stack and _guards(lines, index, rest)
            stack.append(group)
        elif directive in ("elif", "else") and stack:
            group = stack[-1]
            earlier = tuple((expr, not negated) for expr, negated in group.literals)
            head = _head("if", rest) if directive == "elif" else None
            group.current = earlier + ((head,) if head else ())
            if head:
                group.literals.append(head)
        elif directive == "endif" and stack:
            stack.pop()
        elif directive == "define":
            name_match = _DEFINE.match(raw)
            if name_match:
                condition = tuple(lit for g in stack if not g.guard for lit in g.current)
                found.append((name_match.group(1), _Define(path, number, condition)))
    return found


def _logical_lines(text: str) -> list[tuple[int, str]]:
    """``(first line number, text)`` per logical line: comments gone, splices joined.

    A block comment keeps its newlines, so line numbers stay true.
    """
    text = _BLOCK_COMMENT.sub(lambda m: re.sub(r"[^\n]", " ", m.group()), text)
    logical: list[tuple[int, str]] = []
    pending: list[str] = []
    start = 1
    for number, line in enumerate(text.split("\n"), 1):
        if not pending:
            start = number
        stripped = line.rstrip("\r")
        if stripped.endswith("\\"):
            pending.append(stripped[:-1])
            continue
        logical.append((start, _LINE_COMMENT.sub("", " ".join([*pending, stripped]))))
        pending = []
    if pending:
        logical.append((start, _LINE_COMMENT.sub("", " ".join(pending))))
    return logical


def _head(directive: str, rest: str) -> _Literal:
    if directive == "ifdef":
        return (f"defined({rest.split()[0] if rest else ''})", False)
    if directive == "ifndef":
        return (f"defined({rest.split()[0] if rest else ''})", True)
    return (rest, False)


def _guards(lines: list[str], index: int, rest: str) -> bool:
    """Is ``#ifndef X`` at *index* an include guard, an object-like ``#define X`` next?

    A function-like ``#define X(..)`` there is a default definition, not a guard.
    """
    name = rest.split()[0] if rest else ""
    for later in lines[index + 1 :]:
        if not later.strip():
            continue
        match = _DEFINE.match(later)
        return (
            match is not None
            and match.group(1) == name
            and not later[match.end() :].startswith("(")
        )
    return False


class BuildFlags:
    """The ``-D``/``-U`` settings every compilation database entry agrees on."""

    @classmethod
    def of_repo(cls, repo_path: Path) -> BuildFlags | None:
        """What the compilation database of the repo says, None without one."""
        entries = _database_entries(repo_path)
        return cls(entries) if entries else None

    def defines(self, name: str) -> bool | None:
        """Whether every entry defines *name*, False where none does. None where they differ,
        and for a name that the compiler may define."""
        if name in self.values:
            return True
        return None if name in self.mixed or name.startswith("_") else False

    def __init__(self, entries: Iterable[dict[str, str | None]]) -> None:
        self.values: dict[str, str] = {}
        self.undefined: set[str] = set()
        self.mixed: set[str] = set()
        seen: list[dict[str, str | None]] = list(entries)
        names = {name for entry in seen for name in entry}
        for name in names:
            settings = {entry.get(name, "<unset>") for entry in seen}
            if len(settings) != 1:
                self.mixed.add(name)
                continue
            only = next(iter(settings))
            if only is None:
                self.undefined.add(name)
            elif only != "<unset>":
                self.values[name] = only


@dataclass(frozen=True)
class MacroFacts:
    """What the parser reads to pick a multi-arm macro's arm. Small, and picklable for workers."""

    # Repo paths that define one function-like macro more than once: only these
    # read the facts, and only their parse-cache entries carry the digest.
    files: frozenset[str]
    values: tuple[tuple[str, str], ...]
    undefined: frozenset[str]
    mixed: frozenset[str]
    # ``(name, the condition of each of its repo #defines)`` for every scanned name.
    defines: tuple[tuple[str, tuple[tuple[_Literal, ...], ...]], ...]
    # The switch names followed; a name outside it is never decided.
    scanned: frozenset[str]

    @cached_property
    def digest(self) -> str:
        """Changes exactly when an arm choice could change."""
        material = repr(
            (
                self.values,
                sorted(self.undefined),
                sorted(self.mixed),
                self.defines,
                sorted(self.scanned),
            )
        )
        return hashlib.sha256(material.encode()).hexdigest()[:16]


class _Environment:
    """Three-valued answers about names, from :class:`MacroFacts`."""

    def __init__(self, facts: MacroFacts) -> None:
        self.facts = facts
        self.values = dict(facts.values)
        self.defines = dict(facts.defines)

    def defined(self, name: str, own: str, depth: int) -> bool | None:
        if name in self.values or name in self.facts.undefined:
            return name in self.values
        if name in self.facts.mixed or name.startswith("_"):
            return None
        return False if name == own else self._defined_in_repo(name, own, depth)

    def _defined_in_repo(self, name: str, own: str, depth: int) -> bool | None:
        """False when no ``#define`` of *name* in the repo can be read; None when unsure."""
        if name not in self.facts.scanned:
            return None
        conditions = self.defines.get(name, ())
        if not conditions:
            return False if _repo_switch(name, own) else None
        if depth >= _MAX_DEPTH:
            return None
        # Undefined only when no site of it can be read.
        for condition in conditions:
            if self.holds(condition, name, depth + 1) != 0:
                return None
        return False

    def value(self, name: str, own: str, depth: int) -> int | None:
        if name in self.values:
            return _int(self.values[name])  # ``-DNAME=`` expands to nothing: unread
        return 0 if self.defined(name, own, depth) is False else None

    def holds(self, condition: Iterable[_Literal], own: str, depth: int) -> int | None:
        """1 when every literal is true, 0 when one is false, None otherwise."""
        result: int | None = 1
        for expr, negated in condition:
            value = _Evaluator(expr, self, own, depth).run()
            if value is not None:
                value = int(bool(value) != negated)
            if value == 0:
                return 0
            if value is None:
                result = None
        return result


def _repo_switch(name: str, own: str) -> bool:
    """Can *name*, set by no flag and defined nowhere in the repo, be read as unset?

    Only a build switch (``NDEBUG``) or a name in the macro's own family
    (``LIB_DEBUG`` beside ``LIB_ASSERT``): anything else may come from a system
    or generated header the repo does not hold.
    """
    if name in _FLAG_ONLY_NAMES:
        return True
    family = own.split("_", 1)[0]
    return "_" in own and len(family) > 1 and name.startswith(family + "_")


def _int(text: str) -> int | None:
    text = _INT_SUFFIX.sub("", text.strip())
    try:
        return int(text, 0)
    except ValueError:
        return None


class _Evaluator:
    """Recursive descent over one ``#if`` expression; None for anything unread."""

    def __init__(self, expr: str, env: _Environment, own: str, depth: int) -> None:
        self.tokens = _tokens(expr)
        self.at = 0
        self.env, self.own, self.depth = env, own, depth

    def run(self) -> int | None:
        if self.tokens is None or not self.tokens:
            return None
        try:
            value = self._or()
        except (_UnreadError, RecursionError):
            return None
        return value if self.at == len(self.tokens) else None

    def _peek(self) -> str | None:
        return self.tokens[self.at] if self.at < len(self.tokens) else None

    def _take(self) -> str:
        token = self._peek()
        if token is None:
            raise _UnreadError
        self.at += 1
        return token

    def _or(self) -> int | None:
        value = self._and()
        while self._peek() == "||":
            self._take()
            value = _either(value, self._and())
        return value

    def _and(self) -> int | None:
        value = self._compare()
        while self._peek() == "&&":
            self._take()
            value = _both(value, self._compare())
        return value

    def _compare(self) -> int | None:
        left = self._unary()
        operator = self._peek()
        if operator not in ("==", "!=", "<", ">", "<=", ">="):
            return left
        self._take()
        right = self._unary()
        if left is None or right is None:
            return None
        return int(
            {
                "==": left == right,
                "!=": left != right,
                "<": left < right,
                ">": left > right,
                "<=": left <= right,
                ">=": left >= right,
            }[operator]
        )

    def _unary(self) -> int | None:
        if self._peek() == "!":
            self._take()
            value = self._unary()
            return None if value is None else int(not value)
        return self._primary()

    def _primary(self) -> int | None:
        token = self._take()
        if token == "(":
            value = self._or()
            if self._take() != ")":
                raise _UnreadError
            return value
        if token == "defined":
            return self._defined_operand()
        if token[0].isdigit():
            return _int(token)
        if token in ("true", "false"):
            return int(token == "true")
        if self._peek() == "(":
            raise _UnreadError  # a function-like macro or __has_include
        return self.env.value(token, self.own, self.depth)

    def _defined_operand(self) -> int | None:
        """``defined NAME`` or ``defined(NAME)``, after the ``defined`` token."""
        parenthesised = self._peek() == "("
        if parenthesised:
            self._take()
        name = self._take()
        if parenthesised and self._take() != ")":
            raise _UnreadError
        known = self.env.defined(name, self.own, self.depth)
        return None if known is None else int(known)


class _UnreadError(Exception):
    """The expression holds something this evaluator does not read."""


def _truth(value: int | None) -> int | None:
    return None if value is None else int(bool(value))


def _either(left: int | None, right: int | None) -> int | None:
    """Three-valued ``||``: true wins over unknown."""
    truths = (_truth(left), _truth(right))
    if 1 in truths:
        return 1
    return 0 if truths == (0, 0) else None


def _both(left: int | None, right: int | None) -> int | None:
    """Three-valued ``&&``: false wins over unknown."""
    truths = (_truth(left), _truth(right))
    if 0 in truths:
        return 0
    return 1 if truths == (1, 1) else None


def _tokens(expr: str) -> list[str] | None:
    tokens: list[str] = []
    at = 0
    stripped = expr.rstrip()
    while at < len(stripped):
        match = _TOKEN.match(stripped, at)
        if match is None:
            return None
        tokens.append(match.group(1))
        at = match.end()
    return tokens


_DEFINE_BYTES = re.compile(rb"^[ \t]*#[ \t]*define[ \t]+([A-Za-z_]\w*)(\()?", re.MULTILINE)
_UNDEF_BYTES = re.compile(rb"^[ \t]*#[ \t]*undef[ \t]+([A-Za-z_]\w*)", re.MULTILINE)
_NAME = re.compile(r"[A-Za-z_]\w*")
_NOT_NAMES = frozenset({"defined", "true", "false"})


def compute_macro_facts(
    repo_path: Path, sources: Iterable[tuple[str, str, bytes]]
) -> MacroFacts | None:
    """The facts for ``(path, language, bytes)`` of a repo's files; None without a database.

    Reads only bytes already in hand: one regex pass over each C-family file for
    its ``#define`` names, then the ``#if`` conditions of the files that define a
    function-like macro twice and of the files defining the switch names those
    conditions test.
    """
    entries = _database_entries(repo_path)
    if not entries:
        return None
    defined_in: dict[str, list[str]] = defaultdict(list)
    redefined: set[str] = set()
    files: set[str] = set()
    texts: dict[str, bytes] = {}
    for path, language, raw in sources:
        if language in _SCANNED_LANGUAGES and b"define" in raw:
            texts[path] = raw
            if _scan_defines(path, raw, defined_in, redefined) and language == "cpp":
                files.add(path)
    if not files:
        return None
    defines, scanned = _follow_switches(files, defined_in, texts)
    flags = BuildFlags({n: v for n, v in entry.items() if n in scanned} for entry in entries)
    # A flag the repo also #defines or #undefs may not be what the arm sees.
    overridden = (set(flags.values) | flags.undefined) & redefined
    return MacroFacts(
        files=frozenset(files),
        values=tuple(sorted((n, v) for n, v in flags.values.items() if n not in overridden)),
        undefined=frozenset(flags.undefined - overridden),
        mixed=frozenset(flags.mixed | overridden),
        defines=tuple(sorted(defines.items())),
        scanned=frozenset(scanned),
    )


def _scan_defines(
    path: str, raw: bytes, defined_in: dict[str, list[str]], redefined: set[str]
) -> bool:
    """Record *raw*'s ``#define``/``#undef`` names; True when one function-like macro has twins."""
    function_like: Counter[str] = Counter()
    for match in _DEFINE_BYTES.finditer(raw):
        name = match.group(1).decode()
        defined_in[name].append(path)
        redefined.add(name)
        if match.group(2):
            function_like[name] += 1
    redefined.update(m.group(1).decode() for m in _UNDEF_BYTES.finditer(raw))
    return any(n > 1 for n in function_like.values())


def _database_entries(repo_path: Path) -> list[dict[str, str | None]]:
    """The ``-D``/``-U`` settings of every entry of the repo's compilation database.

    Every entry counts, two for one source included (two targets building it
    differently), so a disagreement between them is never hidden.
    """
    from .resolvers.context import ResolverContext

    context = ResolverContext(path_set=set(), stem_map={}, graph=nx.DiGraph(), repo_path=repo_path)
    for candidate in context._compile_commands_candidates():
        try:
            entries = load_json(candidate.read_text(encoding="utf-8"), candidate)
        except (OSError, ValueError):
            continue
        if isinstance(entries, list) and entries:
            return [
                macro_settings_from_tokens(entry_tokens(entry, context._compile_entry_dir(entry)))
                for entry in entries
                if isinstance(entry, dict)
            ]
    return []


def _follow_switches(
    files: set[str], defined_in: dict[str, list[str]], texts: dict[str, bytes]
) -> tuple[dict[str, tuple[tuple[_Literal, ...], ...]], set[str]]:
    """``{name: conditions of its #defines}`` over the names the arms test, a few levels deep."""
    conditions_of: dict[str, list[tuple[str, _Define]]] = {}

    def read(path: str) -> list[tuple[str, _Define]]:
        if path not in conditions_of:
            conditions_of[path] = define_conditions(path, texts[path].decode("utf-8", "replace"))
        return conditions_of[path]

    frontier = {
        n for path in files for _name, d in read(path) for n in _condition_names(d.condition)
    }
    defines: dict[str, tuple[tuple[_Literal, ...], ...]] = {}
    scanned: set[str] = set()
    for _level in range(_MAX_DEPTH):
        frontier -= scanned
        scanned |= frontier
        found: set[str] = set()
        for name in frontier:
            sites = [
                d
                for path in dict.fromkeys(defined_in.get(name, ()))
                for n, d in read(path)
                if n == name
            ]
            defines[name] = tuple(sorted({d.condition for d in sites}))
            found |= {n for d in sites for n in _condition_names(d.condition)}
        frontier = found
    return {name: conds for name, conds in defines.items() if conds}, scanned


def _condition_names(condition: tuple[_Literal, ...]) -> set[str]:
    return {n for expr, _negated in condition for n in _NAME.findall(expr) if n not in _NOT_NAMES}


class ArmChooser:
    """Picks, per macro, the one ``#define`` arm the build reads, for one file's text."""

    def __init__(self, text: str, facts: MacroFacts) -> None:
        self.sites = {define.line: define for _name, define in define_conditions("", text)}
        self.env = _Environment(facts)

    def pick(self, arms: list[Symbol]) -> int | None:
        """The index in *arms* (one macro's twins) of the arm the build reads, or None.

        None when no arm, or more than one, can be shown true with every other false.
        """
        verdicts = []
        for arm in arms:
            site = self.sites.get(arm.start_line)
            if site is None:
                return None
            verdicts.append(self.env.holds(site.condition, arm.name, 0))
        if verdicts.count(1) != 1 or verdicts.count(0) != len(arms) - 1:
            return None
        return verdicts.index(1)


def database_signature(repo_path: Path) -> tuple[tuple[str, int, int], ...]:
    """``(path, mtime, size)`` of each compilation database the repo would read; empty if none."""
    from .resolvers.context import ResolverContext

    probe = ResolverContext(path_set=set(), stem_map={}, graph=nx.DiGraph(), repo_path=repo_path)
    found = []
    for path in probe._compile_commands_candidates():
        try:
            stat = path.stat()
        except OSError:
            continue
        found.append((str(path), stat.st_mtime_ns, stat.st_size))
    return tuple(found)


def _database_files(repo_path: Path) -> set[Path]:
    """Each compilation database the repo would read, and every response file one names."""
    from .resolvers.context import ResolverContext

    context = ResolverContext(path_set=set(), stem_map={}, graph=nx.DiGraph(), repo_path=repo_path)
    named = set(context._compile_commands_candidates())
    for candidate in tuple(named):
        try:
            text = candidate.read_text(encoding="utf-8")
            # Without an ``@``, spelled out or escaped, no entry names a response file.
            entries = load_json(text, candidate) if "@" in text or "\\u0040" in text else ()
        except (OSError, ValueError):
            continue
        for entry in entries if isinstance(entries, list) else ():
            if isinstance(entry, dict):
                entry_tokens(entry, context._compile_entry_dir(entry), named)
    return named


def database_reads(repo_path: Path, paths: Collection[str]) -> set[str]:
    """Those of *paths* (relative to the repo) that are a compilation database or its response file.

    A file that is gone counts while the configuration or a database still names
    it, and a link counts under its own name and its target's. Ceiling: a link
    between the two in a chain of links is not seen.
    """

    def spellings(path: Path) -> set[str]:
        own = os.path.join(os.path.realpath(path.parent), path.name)
        return {os.path.normcase(own), os.path.normcase(os.path.realpath(path))}

    named = {s for path in _database_files(repo_path) for s in spellings(path)}
    names = {os.path.basename(path) for path in named}
    return {
        path
        for path in paths
        if os.path.normcase(PurePosixPath(path).name) in names
        and named & spellings(repo_path / path)
    }


def repo_macro_facts(repo_path: Path) -> MacroFacts | None:
    """:func:`compute_macro_facts` for a repo read from disk, for a parser given no facts."""
    from .traverser import FileTraverser

    if not database_signature(repo_path):
        return None  # no database: nothing to read the repo for
    sources: list[tuple[str, str, bytes]] = []
    for info in FileTraverser(repo_path).traverse():
        if info.language not in _SCANNED_LANGUAGES:
            continue
        try:
            sources.append((info.path, info.language, Path(info.abs_path).read_bytes()))
        except OSError:
            continue
    return compute_macro_facts(repo_path, sources)
