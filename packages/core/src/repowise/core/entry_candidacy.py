"""Who *may* be an execution entry point — the shared candidacy rule.

Candidacy and ordering are two questions. This module owns the first: given a
path and its language, can this file be where a reader enters the system at
all? Ordering — which of the survivors comes first — lives in
:mod:`repowise.core.generation.entry_points`, which reads the rules here.

It sits at the ``core`` layer beside :mod:`repowise.core.test_paths`, for the
reason that one gives: the question is asked during ingestion *and* downstream,
so it cannot live under ``ingestion/`` without generation and analysis
importing across a layer to reach it. **The decision is made once, at
ingestion** — :func:`not_an_execution_start` is what stops
``FileInfo.is_entry_point`` being set on a name-derived guess the file's
language or position contradicts. The knowledge-graph curator and the tour
scorer call it again on stored rows, so a re-derivation and the stored flag can
never disagree: they are the same code.

Nothing here touches a DB, a graph or an LLM — the language registry is a pure
data table — so every rule is unit-testable directly.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Mapping
from functools import cache
from pathlib import PurePosixPath
from typing import Any

from .pyparse import parse_python

# Generic module stems that *dispatch or re-export* rather than start a program.
# ``index`` (a JS/TS barrel or a per-language resolver shell) and ``mod`` (a Rust
# module root) gather siblings; they are glue, not a control-flow front door.
# Distinct from the registry's broader generic-entry set (main/app/server/cli/…),
# which are genuine execution starts.
GLUE_STEMS: frozenset[str] = frozenset({"index", "mod"})

# A glue-stem file is only plausibly a real entry when it sits at or very near a
# package root. Buried deeper, it is a dispatch/re-export leaf (a resolver's
# ``index.py`` nested under ``ingestion/resolvers/dotnet/``), never where a
# reader enters the system.
SHALLOW_ENTRY_DEPTH = 1

# Language tags recorded by indexes written before language normalisation.
# None is a registry spec tag, so on a current index every member is inert
# (measured: 0 flagged files carry one across 42 indexes); they matter only for
# surfaces reading a stored ``language`` string off an older index.
_NON_CODE_ALIASES: frozenset[str] = frozenset(
    {"md", "yml", "txt", "html", "css", "csv", "xml", "svg", "rst", "text", "ini", "cmake"}
)


@cache
def conventional_entry_stems() -> frozenset[str]:
    """Filename stems that name a real execution start.

    Registry-derived, so a language that adds an entry stem is covered here
    too, minus the glue stems above so ``index``/``mod`` cannot be both at
    once.

    Resolved on first use, not at import, for the reason
    :func:`repowise.core.test_paths.is_test_path` gives: the registry lives
    under ``ingestion/``, and importing anything from there runs
    ``ingestion/__init__``, which imports the traverser, which imports this
    module.
    """
    from .ingestion.languages.registry import REGISTRY

    return REGISTRY.entry_filename_stems() - GLUE_STEMS


@cache
def non_code_entry_languages() -> frozenset[str]:
    """Languages that describe or wire the system rather than start it.

    Config/markup/data plus infra: a ``server.json`` or a ``Dockerfile`` is
    never where execution starts, however entry-like its name.
    """
    from .ingestion.languages.registry import REGISTRY

    return REGISTRY.config_languages() | REGISTRY.infra_languages() | _NON_CODE_ALIASES


def entry_point_depth(path: str) -> int:
    """Directory depth — 0 for a root file, 1 for one level deep, etc."""
    return max(0, len(PurePosixPath(path).parts) - 1)


def is_glue_leaf(path: str) -> bool:
    """True for a generic-glue stem nested below the shallow band.

    These define real symbols (so ``_is_barrel`` keeps them) yet are
    dispatch/re-export leaves, not execution entry points — excluded from the
    orientation entry-point list and never seeded as a tour entry point.
    """
    return (
        PurePosixPath(path).stem.lower() in GLUE_STEMS
        and entry_point_depth(path) > SHALLOW_ENTRY_DEPTH
    )


#: C-family headers: they declare what a source file defines, and execution
#: never starts in one, whatever its name (an ``app.h`` beside the real main).
#: ``.cuh`` is CUDA's header (``GPU_HEADER_EXTENSIONS`` in the C++ spec).
_HEADER_SUFFIXES: tuple[str, ...] = (
    ".h", ".hh", ".hpp", ".hxx", ".h++", ".inl", ".ipp", ".tpp", ".cuh",
)


def is_header(path: str) -> bool:
    """Whether *path* is a C-family header."""
    return path.lower().endswith(_HEADER_SUFFIXES)


def not_an_execution_start(path: str, language: str) -> bool:
    """True for a file that cannot be where a reader enters the system.

    Config/data files (``server.json``) describe the system, deep
    generic-glue leaves (a resolver's ``index.py``) dispatch within it and a
    C-family header declares it — none is an execution start.

    **Not the whole candidacy rule.** The knowledge-graph curator and the tour
    scorer both drop adjacent layers and support paths beside this call, and
    the curator drops re-export barrels; those need a layer map or parsed
    files, so they stay where their inputs are. This owns the conditions
    that need only a path and a language, which is what lets ingestion apply
    them too. :func:`declared_program_start` adds what the source says.
    """
    return language in non_code_entry_languages() or is_glue_leaf(path) or is_header(path)


# Languages whose program start is something the source itself declares, so a
# filename guess (``server.go``, ``lib.rs``, ``Server.java``) can be checked
# against the file instead of trusted.
_GO_PACKAGE_RE = re.compile(r"^package\s+(\w+)", re.MULTILINE)
_ANY_MAIN_RE = re.compile(r"\bmain\s*\(")
#: Cargo target directories besides ``src/bin`` (examples, benches, tests).
_CARGO_AUX_DIRS: frozenset[str] = frozenset({"examples", "benches", "tests"})
_GO_MAIN_RE = re.compile(r"^[ \t]*func\s+main\s*\(\s*\)", re.MULTILINE)
# ``func main() {}``: a c-archive or c-shared library (a SQLite extension) must
# declare one to build, and its code runs when the host calls an export.
_GO_EMPTY_MAIN_RE = re.compile(
    # A block comment cannot run past its own ``*/``, so a body that is not
    # empty fails in one pass rather than after every split of its comments.
    r"^[ \t]*func\s+main\s*\(\s*\)\s*\{(?:\s|//[^\n]*|/\*[^*]*\*+(?:[^/*][^*]*\*+)*/)*\}",
    re.MULTILINE,
)
_PYTHON_MAIN_GUARD_RE = re.compile(
    r"""^if\s+(?:__name__\s*==\s*['"]__main__['"]|['"]__main__['"]\s*==\s*__name__)\s*:""",
    re.MULTILINE,
)


def has_python_main_guard(text: str) -> bool:
    """Whether a Python file runs something when it is started as a script."""
    return _PYTHON_MAIN_GUARD_RE.search(text) is not None


def go_main_is_empty(text: str) -> bool:
    """Whether a Go file's ``func main()`` has an empty body, so nothing starts there."""
    return _GO_EMPTY_MAIN_RE.search(text) is not None


def is_cargo_binary_path(path: str) -> bool:
    """Whether *path* is a Cargo binary target root by Cargo's layout.

    ``src/main.rs``, ``src/bin/<name>.rs`` and ``src/bin/<name>/main.rs``, in
    any member crate. Ceiling: a ``[[bin]]`` whose ``path`` leaves that layout
    is not read from ``Cargo.toml``; upgrade by reading the manifests the
    traverser already scans for packages.
    """
    parts = PurePosixPath(path).parts
    if len(parts) < 2 or not parts[-1].endswith(".rs"):
        return False
    if parts[-1] == "main.rs" and parts[-2] == "src":
        return True
    if len(parts) >= 3 and parts[-2] == "bin" and parts[-3] == "src":
        return True
    return len(parts) >= 4 and parts[-1] == "main.rs" and parts[-3] == "bin" and parts[-4] == "src"


def declared_program_start(
    language: str, path: str, text: str | None, *, whole: bool, named: bool
) -> bool | None:
    """Whether the source says this file starts a program.

    ``True``: it does (a Go ``package main`` with a non-empty ``func main()``, a Cargo
    binary root, a Python ``if __name__ == "__main__":`` guard, a Java
    ``main`` or Spring Boot start). ``False``: the language decides it from the
    source and this file does not, so a filename guess is contradicted (a
    ``server.go`` in a library package, a ``lib.rs``, a ``Server.java`` with no
    ``main``, an empty or declaration-only ``server.py``). ``None``: no say,
    and the caller keeps whatever the name suggested.

    *text* is the file's source (``None`` if unreadable) and *whole* whether it
    is all of it: a positive needs only the part that shows it, a negative
    that rests on something being absent needs the whole file. *named* says a
    filename or manifest already proposed the file; only then is a Python
    module parsed for the declaration-only negative, which costs a parse.
    """
    if language == "rust":
        if is_cargo_binary_path(path):
            return True
        # Cargo's other targets (examples, benches, tests, a build script, a
        # ``[[bin]]`` ``main.rs`` at a custom path) keep whatever their name
        # says; a crate's library modules are no start.
        parts = PurePosixPath(path).parts
        if parts[-1] in ("build.rs", "main.rs") or _CARGO_AUX_DIRS.intersection(parts[:-1]):
            return None
        return False
    if text is None:
        return None
    if language == "go":
        package = _GO_PACKAGE_RE.search(text)
        if package is None:
            return None
        if package.group(1) != "main":
            return False
        if _GO_MAIN_RE.search(text):
            return not go_main_is_empty(text)
        return False if whole else None
    if language == "java":
        if declares_java_main(language, text) or boots_application(language, text):
            return True
        # Only contradict the name when nothing called ``main`` is declared at
        # all, so a ``main`` form the pattern above does not know (a Java 21
        # instance ``void main()``) never costs a real entry.
        return False if whole and not _ANY_MAIN_RE.search(text) else None
    if language == "python":
        if has_python_main_guard(text):
            return True
        if (
            named
            and whole
            and python_declares_only(text)
            and not _python_names_a_target(path, text)
        ):
            return False
    return None


# A shell command that runs a Python script: ``./manager.py``, ``exec ./x.py``,
# ``python3 tools/run.py``. Only a command, never a mention: the script must
# open the command (``./x.py``) or follow an interpreter, so ``pytest x.py`` or
# ``pip install -e .`` never count. ``cd <dir>`` lines move where a relative
# one points; a ``cd`` to anything else stops the resolution.
_SHELL_COMMENT_RE = re.compile(r"(?:^|\s)#.*$")
_SHELL_SEPARATOR_RE = re.compile(r"&&|\|\||;")
_SHELL_CD_RE = re.compile(r"^cd\s+(\S+)$")
_SHELL_PLAIN_DIR_RE = re.compile(r"[\w./-]+")
_SHELL_RUNS_PY_RE = re.compile(
    r"^(?:exec\s+)?"
    r"(?:(?:python[\d.]*|uv\s+run(?:\s+python[\d.]*)?|poetry\s+run\s+python[\d.]*)\s+"
    r"([\w./-]+\.py)|(\./[\w./-]+\.py))(?![\w.])"
)
#: Scripts a launcher runs to build or install, not the program.
_SHELL_SETUP_STEMS: frozenset[str] = frozenset({"setup", "conftest"})


def shell_launched_paths(script_path: str, text: str) -> set[str]:
    """Candidate repo paths of the Python scripts the shell script at
    *script_path* runs; the caller keeps the ones that exist.

    A relative path resolves against both places a launcher is run from, its
    own directory and the repo root, each moved by every plain ``cd <dir>``
    before it; a ``cd`` into a variable goes back to those two. Ceiling: a
    path built from a variable (``$DIR/x.py``) is not followed.
    """
    start = {PurePosixPath(script_path).parent, PurePosixPath(".")}
    cwds = start
    found: set[str] = set()
    commands = (
        cmd.strip()
        for line in text.splitlines()
        for cmd in _SHELL_SEPARATOR_RE.split(_SHELL_COMMENT_RE.sub("", line))
    )
    for command in commands:
        if not command:
            continue
        if m := _SHELL_CD_RE.match(command):
            target = m.group(1)
            # ``cd "$DIR"`` is, by the usual idiom, back to the script's own
            # directory; the caller keeps only paths that exist.
            plain = _SHELL_PLAIN_DIR_RE.fullmatch(target)
            cwds = {_join_posix(cwd, target) for cwd in cwds} if plain else start
            continue
        if m := _SHELL_RUNS_PY_RE.match(command):
            script = m.group(1) or m.group(2)
            if PurePosixPath(script).stem not in _SHELL_SETUP_STEMS:
                found.update(str(_join_posix(cwd, script)) for cwd in cwds)
    return {p for p in found if not p.startswith("..")}


def _join_posix(base: PurePosixPath, rel: str) -> PurePosixPath:
    """*rel* joined onto *base*, with ``.`` and ``..`` folded."""
    parts = list(base.parts) if str(base) != "." else []
    for part in rel.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            if not parts:
                return PurePosixPath("..")
            parts.pop()
        else:
            parts.append(part)
    return PurePosixPath(*parts) if parts else PurePosixPath(".")


#: Languages :func:`declared_program_start` reads the source of.
PROGRAM_START_SOURCE_LANGUAGES: frozenset[str] = frozenset({"go", "java", "python"})


#: Top-level function names a server or runner is pointed at (``uvicorn app:app``).
_PYTHON_TARGET_NAMES: frozenset[str] = frozenset(
    {"app", "application", "main", "run", "cli", "handler", "lambda_handler", "create_app"}
)


#: ``typing`` calls that name a type: an assignment of one starts nothing.
_TYPE_DECLARATIONS: frozenset[str] = frozenset({"TypeVar", "ParamSpec", "TypeVarTuple", "NewType"})


def _python_names_a_target(path: str, text: str) -> bool:
    """Whether a declaration-only module still defines what a runner starts: a
    top-level function named like a target or like the module itself."""
    try:
        body = parse_python(text).body
    except (SyntaxError, ValueError):
        return True
    names = _PYTHON_TARGET_NAMES | {PurePosixPath(path).stem}
    return any(
        isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef) and n.name in names for n in body
    )


def python_declares_only(text: str) -> bool:
    """Whether a Python module only declares: imports, classes, functions, a
    docstring, type variables and ``__all__``, with no statement that runs anything.

    An empty ``__init__.py`` and a schema module of dataclasses are both
    declaration-only, also when their imports sit under ``if TYPE_CHECKING:``
    or a ``try``/``except ImportError``; ``app = Litestar(...)`` or ``main()``
    at module level is not. Unparseable source answers ``False``, so it is
    left to the name.
    """
    try:
        body = parse_python(text).body
    except (SyntaxError, ValueError):
        return False
    return _declares_only(body)


def _declares_a_type(value: ast.expr) -> bool:
    """``TypeVar("T")`` and its kin, plain or behind a module (``t.TypeVar``)."""
    if not isinstance(value, ast.Call):
        return False
    called = value.func
    name = called.attr if isinstance(called, ast.Attribute) else getattr(called, "id", "")
    return name in _TYPE_DECLARATIONS


def _declares_only(body: list) -> bool:
    for node in body:
        if isinstance(
            node,
            ast.Import
            | ast.ImportFrom
            | ast.ClassDef
            | ast.FunctionDef
            | ast.AsyncFunctionDef
            | ast.Pass,
        ):
            continue
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            continue  # a docstring or a bare literal
        if isinstance(node, ast.Assign) and all(
            isinstance(t, ast.Name) and t.id == "__all__" for t in node.targets
        ):
            continue
        if isinstance(node, ast.Assign) and _declares_a_type(node.value):
            continue
        if isinstance(node, ast.AnnAssign) and node.value is None:
            continue
        if isinstance(node, ast.If) and _declares_only(node.body) and _declares_only(node.orelse):
            continue  # ``if TYPE_CHECKING:`` and version-gated imports
        if (
            isinstance(node, ast.Try)
            and _declares_only(node.body)
            and all(_declares_only(h.body) for h in node.handlers)
            and _declares_only(node.orelse)
            and _declares_only(node.finalbody)
        ):
            continue
        return False
    return True


# Spring Boot's own start, each form naming the application class it boots:
# ``SpringApplication.run(App.class, args)``, its builder form, and Kotlin's
# ``runApplication<App>()``. The JVM dynamic hints read the same patterns to link
# the call to that class. The annotation must open a line, so a Javadoc
# ``{@link SpringBootApplication}`` does not count.
SPRING_BOOT_RUN_RE = re.compile(r"SpringApplication\.run\s*\(\s*([A-Z]\w*)\s*\.class")
SPRING_BOOT_BUILDER_RE = re.compile(r"new\s+SpringApplicationBuilder\s*\(\s*([A-Z]\w*)\s*\.class")
KOTLIN_RUN_APPLICATION_RE = re.compile(r"\brunApplication\s*<\s*([A-Z]\w*)\s*>")
_SPRING_BOOT_ANNOTATION_RE = re.compile(r"^\s*@SpringBootApplication\b", re.MULTILINE)
_APPLICATION_MAIN_PATTERNS = (
    SPRING_BOOT_RUN_RE,
    SPRING_BOOT_BUILDER_RE,
    KOTLIN_RUN_APPLICATION_RE,
    _SPRING_BOOT_ANNOTATION_RE,
)
#: Languages :func:`boots_application` reads. Ceiling: Spring Boot only;
#: Micronaut's ``Micronaut.run`` or Quarkus's ``@QuarkusMain`` would join here.
APPLICATION_MAIN_LANGUAGES: frozenset[str] = frozenset({"java", "kotlin"})


def boots_application(language: str, text: str) -> bool:
    """Whether *text*, a file's source, starts a framework application.

    That is where execution starts as surely as a manifest says so, whatever
    the file is named, so the entry-point ranking puts it with the
    manifest-declared entries.
    """
    return language in APPLICATION_MAIN_LANGUAGES and any(
        p.search(text) for p in _APPLICATION_MAIN_PATTERNS
    )


# A Java program's start: ``public static void main(String[] args)``, in either
# modifier order, array or varargs. It starts execution whatever the class is
# named (aeron's ``MediaDriver``, ``ArchiveTool``), so the file is an entry
# point; it ranks by name like any other, since a library ships many tool mains.
_JAVA_MAIN_RE = re.compile(
    r"\b(?:public\s+static|static\s+public)\s+(?:final\s+)?void\s+main\s*\("
    r"\s*(?:final\s+)?String\s*(?:\[\s*\]\s*\w+|\.\.\.\s*\w+|\w+\s*\[\s*\])\s*\)"
)


def declares_java_main(language: str, text: str) -> bool:
    """Whether *text*, a Java file's source, declares a program's ``main``."""
    return language == "java" and _JAVA_MAIN_RE.search(text) is not None


def is_reachability_root(node_data: Mapping[str, Any]) -> bool:
    """Whether a file node is reached from outside the graph (dead-code exempt).

    Every entry point is a root; the root flag adds files a runner loads without
    them being entries. Reading both also covers stamps that set only the entry
    flag and rows stored before the root flag existed.
    """
    return bool(node_data.get("is_reachability_root") or node_data.get("is_entry_point"))
