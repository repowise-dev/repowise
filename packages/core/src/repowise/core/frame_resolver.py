"""Profile frames joined to indexed symbols, precision first.

A frame names a file, a line and a function as a profiler or a runtime wrote
them. :func:`resolve_frames` joins each to the symbol of the indexed commit
that ran it, or skips it and says why. Nothing is guessed: a skipped frame is
counted under its reason, and a frame that resolves passed two independent
checks, the span lookup and a second signal from the frame itself.

Kept apart from :mod:`repowise.core.stack_trace` on purpose. That module reads
pasted traces and matches a frame to a repo file by path suffix, which is right
for a trace copied from anywhere and wrong for a profile: a profile can carry
frames from another checkout of the same project, and a suffix match would
attach them here. This module accepts a frame only under the root the caller
names: the checkout, or the directory the code ran from (a container's
``/app``), whose files the checkout holds.
"""

from __future__ import annotations

import ast
import functools
import posixpath
import re
from collections import Counter
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import unquote

from repowise.core.callable_spans import body_span
from repowise.core.code_origin import path_origin
from repowise.core.fs_walk import PYTHON_ENV_DIRS
from repowise.core.jinja_setup import ALL_LAYOUTS, JinjaSetup, Layout, run_layouts
from repowise.core.pyparse import parse_python
from repowise.core.symbol_spans import symbol_at

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence

    from repowise.core.workspace.repo_index import IndexedSymbol

FrameLanguage = Literal[
    "go", "python", "javascript", "rust", "java", "kotlin", "pascal", "csharp", "c", "cpp",
    "php",
]

#: JVM frames: no file of their own, placed by class name (:func:`place_jvm_frames`).
_JVM = frozenset({"java", "kotlin"})
#: Frames that name a type and a method, not a line: a JVM frame, a .NET one
#: (:func:`place_clr_frames`), a PHP one (:func:`place_php_frames`).
_BY_NAME = frozenset({*_JVM, "csharp", "php"})
#: Source files a JVM class may be compiled from, as its frames are placed on them.
JVM_SOURCE_SUFFIXES = (".java", ".kt")

#: Why a frame was not joined. A frame is counted under exactly one.
SkipReason = Literal[
    # not under the checkout root (runtime, dependency, other checkout), or in an
    # installed Python environment inside it (a ``.venv``)
    "outside_root",
    "unsupported_language",
    "bad_line",  # no 1-based line
    "dirty",  # the file differs from the indexed commit and was not parsed as it is on disk
    "edited",  # the function's body differs from the indexed one (an uncommitted edit)
    "changed_since_profile",  # the code profiled differs from the indexed commit's (another commit)
    "generated",
    "compiler_made",  # JVM: a compiler-made bridge, accessor, or lambda trampoline in a maintained file
    "vendored",  # a dependency installed inside the checkout (node_modules, a venv)
    "not_indexed",  # under the root, but the index has no such file
    "no_span",  # no indexed symbol holds (JavaScript: starts at) the line
    "ambiguous",  # several indexed functions fit and nothing in the frame picks one
    "no_second_signal",  # the frame lacks the field its language is checked on
    "no_source",  # JavaScript and Pascal: the source needed to check the frame could not be read
    "second_signal_mismatch",
    "inlined_line",  # Kotlin: a line past the file's end (inlined code) whose method no name singles out
    # Python: a def nested in an indexed function, named only by its own name
    # (``co_name``), that the index holds no symbol for (:attr:`FrameResolution.nested`)
    "nested_def",
    # A Jinja template's frame whose compiled line maps to no one template line:
    # the template does not compile here, or the frame's function is not the
    # compiled function holding its line (:func:`jinja_template_line`)
    "unmapped_template",
]

_CALLABLE_KINDS = frozenset({"function", "method", "constructor"})
#: A shared library's file name: ``libz.so.1.2.13``, ``libfoo.dylib``, ``foo.dll``.
SHARED_LIBRARY_RE = re.compile(r"\.so(?:\.\d+)*$|\.dylib$|\.dll$", re.IGNORECASE)
_DRIVE_RE = re.compile(r"^[A-Za-z]:/")
# What may stand on a JavaScript line before the function that line declares:
# keywords, a binding or property name, ``=`` and ``:``. A bracket, a call, a
# string, a separator or an arrow before the frame's column means some other
# function could start there, so the column does not single out the symbol.
_JS_HEAD_RE = re.compile(r"[\w$.\s=:*#\[\]\ufeff]*")
#: What follows a parameter list that opens a function: an arrow (after an
#: optional return type) for an arrow function, a body for a ``function``.
_ARROW_REST_RE = re.compile(r"\s*(?::[^=]*?)?=>")
_BODY_REST_RE = re.compile(r"\s*(?::[^{]*?)?\{")
#: An arrow function's start at the frame's column: ``async``, generic
#: parameters, then a parameter list or one bare parameter.
_ARROW_HEAD_RE = re.compile(r"(?:async\s*)?(?:<[^()]*>\s*)?")
_BARE_ARROW_RE = re.compile(r"[A-Za-z_$][\w$]*\s*=>")
#: ``const``, ``let`` or ``var`` binding a name, under an optional type
#: annotation, up to its ``=``; ``{name}`` is the escaped name.
_JS_BINDING = r"\s*(?:export\s+)?(?:const|let|var)\s+{name}(?:\s*:[^=;]*)?\s*=\s*"
#: ``function`` (or ``async function``) before the parameter list V8 starts it at.
_JS_FUNCTION_KEYWORD = r"(?P<fn>(?:async\s+)?function\b\s*\*?\s*[\w$]*\s*)?"
#: One or more arrow heads in a row, each returning the next function: the
#: ``(fn) => `` of ``const catchAsync = (fn) => (req, res, next) => ...``.
_JS_CURRIED = (
    # ``async`` is a keyword only before a space or a bracket, so ``asyncx =>``
    # reads one way and the match never backtracks between the two.
    r"(?:(?:async(?:\s+|(?=[(<]))|(?=[(<A-Za-z_$]))(?:<[^()]*>\s*)?"
    r"(?:\([^()]*\)|[A-Za-z_$][\w$]*)\s*(?::[^=]*?)?=>\s*)+"
)
#: One or more calls opened in a row, each by a plain name, up to its first
#: argument: the ``catchAsync(`` of ``const createUser = catchAsync(async (req,
#: res) => ...)``. A method call (``users.map(``, ``store.subscribe(``) passes
#: a callback, not the binding's own function, and a timer's callback runs
#: with the binding holding the timer, so neither is read. Ceiling: a wrapper
#: reached through a member (``api.wrap(``) is not read either.
_JS_WRAPPER_CALLS = (
    r"(?:(?!(?:async|await|new|function|typeof|void|yield|delete|class|setTimeout|setInterval"
    r"|setImmediate|queueMicrotask|requestAnimationFrame|requestIdleCallback)\b)"
    r"[A-Za-z_$][\w$]*\s*(?:<[^()]*>\s*)?\(\s*)+"
)
#: Index kinds of a ``const``/``let``/``var`` whose value is not itself a function.
_JS_BINDING_KINDS = frozenset({"variable", "constant"})


@dataclass(frozen=True)
class ProfileFrame:
    """One frame as the profiler wrote it.

    *line* is 1-based: the executing line for Go, Python, Pascal and the JVM,
    the function's start line for JavaScript (V8 records no executing line); 0
    when the profiler wrote none. *column* is the 1-based column V8 gives for
    a function's start. *start_line* is the function's start line where the
    format records it (Go ``s=``). *function* is the name the profiler gave:
    Python's ``co_qualname`` (or ``co_name``), Go's function name, V8's
    ``functionName``, Pascal's DWARF name, a JVM ``class.method`` with its
    parameter types or descriptor when the profiler wrote them
    (:func:`parse_jvm_frame`), a .NET ``Module!Namespace.Type.Method(params)``
    (:func:`parse_clr_frame`), which carries no line.
    """

    path: str
    line: int
    language: FrameLanguage
    function: str = ""
    column: int | None = None
    start_line: int | None = None
    calls: int | None = None


@dataclass(frozen=True)
class ResolvedFrame:
    #: Position of the frame in the input.
    index: int
    #: Repo-relative POSIX path, spelled as the index spells it.
    path: str
    #: The symbol that ran the frame; None when it ran the file's module body.
    symbol: IndexedSymbol | None
    #: The frame was a closure, lambda, generator expression or nested function
    #: with no symbol of its own, charged to the symbol (or file) around it.
    folded: bool = False
    #: A Jinja template's frame: the template line it ran, *path* the template
    #: (*symbol* None). A template has no symbols; its row is the line.
    template_line: int | None = None


@dataclass(frozen=True)
class FrameResolution:
    resolved: tuple[ResolvedFrame, ...]
    #: Per input frame: why it was skipped, or None when it resolved.
    reasons: tuple[SkipReason | None, ...]
    #: Per ``nested_def`` frame, by its position in the input: the indexed
    #: function it is written in. The frame stays skipped (no row, no self
    #: time); a caller chain may pass through it to that function.
    nested: Mapping[int, ResolvedFrame] = field(default_factory=dict)

    @property
    def skipped(self) -> dict[SkipReason, int]:
        """Frames per skip reason. A reason no frame hit is absent, not zero."""
        return dict(Counter(r for r in self.reasons if r is not None))


#: What a frame resolved to: the symbol (None for the file) and whether it was folded.
_Hit = tuple["IndexedSymbol | None", bool]


@dataclass(frozen=True)
class _Nested:
    """A ``nested_def`` frame: a def written inside *symbol* that has no symbol of its own."""

    symbol: IndexedSymbol


@dataclass(frozen=True)
class _Template:
    """A Jinja template's frame, at *line* of its template."""

    line: int


@dataclass(frozen=True)
class WorkingTreeFile:
    """A file that differs from the indexed commit, parsed as the profiled code had it.

    A profile of uncommitted code carries the lines on disk, and one of an
    older or newer commit that commit's lines, so its frames are checked
    against *symbols* (that parse) and join only to a function whose source
    reads as it does at the indexed commit: *unchanged* maps
    such a function's id to its indexed symbol. An edited function, one the
    index lacks, and the file's module body never join; nor does a JavaScript
    frame, which joins by position alone, so a function moved onto the
    profiled position would pass.
    """

    symbols: Sequence[IndexedSymbol]
    unchanged: Mapping[str, IndexedSymbol]


def resolve_frames(
    frames: Iterable[ProfileFrame],
    *,
    root: str,
    symbols_by_file: Mapping[str, Sequence[IndexedSymbol]],
    dirty_paths: Collection[str] = (),
    origins: Mapping[str, str] | None = None,
    read_lines: Callable[[str], Sequence[str] | None] | None = None,
    working_tree: Mapping[str, WorkingTreeFile] | None = None,
    changed_reason: SkipReason | None = None,
    jinja_setup: JinjaSetup | None = None,
    executing: bool = False,
) -> FrameResolution:
    """Join *frames* to the symbols of one indexed commit.

    *root* is the directory the profiled code ran from, as the runtime saw it
    (an OS path; ``file://`` URLs in frames are decoded): the checkout by default, or the directory a container or deploy ran it from
    (``/app``), whose files are the checkout's. *read_lines* reads the
    checkout, so the two need not be one directory. *symbols_by_file* holds the
    indexed commit's symbols per repo-relative file; an indexed file with no
    symbols maps to an empty sequence. *dirty_paths* are repo-relative files
    that differ from that commit. *origins* is the stored ``code_origin`` per
    file; a file without one falls back to :func:`path_origin`. *read_lines*
    returns a repo-relative file's lines from the checkout, for the JavaScript
    checks, Python decorator lines and Pascal nested routines; without it those
    frames are skipped. A dirty file in *working_tree* (keyed as the index
    spells it) is resolved against its on-disk parse instead and joins only
    its unchanged functions (:class:`WorkingTreeFile`); any other dirty file
    is skipped whole. *changed_reason*, when given, counts those skips (a
    ``dirty`` file, an ``edited`` function) under itself: a profile of
    another commit than the indexed one (``changed_since_profile``).
    *jinja_setup* is the repo's Jinja whitespace settings
    (:func:`~repowise.core.jinja_setup.read_jinja_setup`): a template frame
    then maps under the settings of the environments the run shows rendering,
    instead of under all four.

    Second signals, after the span lookup: Go needs the index start line to
    equal the frame's ``start_line``; Python needs the frame's qualified name
    to be a dotted tail of the symbol's; JavaScript joins by position only:
    exactly one indexed function starts on the frame's line, and nothing but
    names, keywords, ``=`` and ``:`` stands before the frame's column, so it is
    the first function the line can start, or, outside every indexed function,
    the frame starts at the first argument of the wrapper call a ``const``
    binds (``const h = catchAsync(async (req, res) => ...)``, a handler the
    index holds as a variable), and joins that binding; Pascal needs the frame's name, in any
    case, to be a dotted tail of the symbol's. A JVM frame (Java, Kotlin) needs
    the method name and class to agree with the innermost method at its line;
    with no line it joins by name (:func:`_name_join`): the one method of that
    name in that class, else the one whose parameter count (and types) match
    the frame's, else ``ambiguous``. A C# frame (``dotnet-trace``) has no line
    and always joins by name, the same way, its CLR parameter types read as
    C# spells them (``int32`` as ``int``, ``System.String`` as ``string``).
    A PHP frame (XHProf) names ``Namespace\\Class::method`` and no file: it is
    placed on the one indexed file declaring that fully qualified class
    (:func:`place_php_frames`) and joins the one method of that name the class
    declares, PHP names being case-insensitive; with a line (Excimer), the
    line must lie in that method.
    Rust needs the demangled name
    (``crate::module::Type::method``, ``<Type as Trait>::method``; hash and
    generic arguments cut) to agree with the innermost function at its line,
    or with the function an attribute on its line (``#[instrument]``) sits on;
    a Rust frame with no line joins by name only when the file defines one
    ``fn`` of that name. C and C++ need the demangled name
    (``ns::Class::method``, with or without template arguments and
    parameters) to agree with the innermost function at its line, and for a
    method its class. A frame is never put on one overload of several by
    name alone.

    Folding, when the frame's own function has no symbol: a Go closure
    (``Outer.func1``) whose start line lies inside ``Outer``; a Python frame
    whose qualified name runs through ``<locals>`` or ends in ``<lambda>``,
    ``<genexpr>`` or a comprehension, charged to the symbol its enclosing name
    matches; a JavaScript function that starts on a body line of an indexed
    function, or that its arrow returns on its first line
    (``const wrap = (fn) => (req, res) => ...``); a Rust closure or async body (``{{closure}}``, ``{closure#0}``,
    ``{async_block#0}``) whose enclosing name matches, or one outside any
    function into the file; a C++ lambda or a method of a class local to a
    function (``Outer::run()::Visitor::visit``) whose enclosing function is
    the symbol at its line; a Pascal nested routine declared inside the symbol
    above the frame's line. Module bodies (Python ``<module>``, the Go package
    initializer, the CommonJS wrapper at 1:1, a JVM static initializer, a
    Pascal program or unit block) resolve to the file, and a Python frame on a
    decorator line resolves to the function it decorates. A JVM lambda
    (``lambda$name$0``, Kotlin ``name$lambda$0``) and a method of an anonymous class (``Outer$1``) fold
    into the method at their line; compiler-made accessors and bridges
    (``access$000``, ``$default``, ``$$Lambda``, ``$$`` proxies) are
    ``generated``. A C# lambda (``<Run>b__2_0``), local function
    (``<Run>g__Local|2_0``) or iterator or async state machine
    (``<Run>d__3.MoveNext``) folds into the method it is written in, by name;
    a lambda in a static field initializer, into the file.

    A Python frame named only by its own name (``co_name``, as pyinstrument's
    speedscope output writes it: ``_do``, not ``load.<locals>._do``) whose line
    lies inside an indexed function, where the source holds a ``def`` of that
    name nested in that function, is skipped as ``nested_def`` and kept in
    :attr:`FrameResolution.nested` with the function it is written in: it gets
    no row of its own, but a caller chain may pass through it.

    *executing* reads each frame as an error tracker reports it (Sentry,
    OpenTelemetry): its line and column are where the code was running, not
    where its function starts, and a Go frame may carry no start line. A
    JavaScript frame then joins the innermost indexed function holding its
    line whose name its own last name segment equals (``async``, ``new``
    and `` [as x]`` cut); an anonymous one folds into the one function holding
    the line, only when no indexed function starts on that line and nothing
    before its column opens one (:func:`_javascript_executing`). A Go frame
    with no start line joins the innermost function holding its line whose
    receiver and name agree with the frame's (``(*T).M``, ``T.M``, ``F``
    after the package path), a closure folding into it (:func:`_go_executing`).
    A .NET frame with a file and line joins the innermost function holding
    its line when its type and method name it, a lambda, local function or
    state machine folding into the method it is written in (:func:`_csharp_executing`).
    Every other language reads its line as it does for a profile. The caller
    passes only frames of code that reads here as it ran (a checked commit).
    """
    paths = _PathMap(root, symbols_by_file, dirty_paths)
    reader = _read_once(read_lines) if read_lines is not None else None
    run_frames = tuple(frames)
    jinja_modes = _jinja_modes(run_frames)
    layouts = (
        run_layouts(
            jinja_setup,
            (frame.path.replace("\\", "/") for frame in run_frames),
            (rel for frame in run_frames if (rel := paths.relative(frame.path)) is not None),
        )
        if jinja_modes
        else ALL_LAYOUTS
    )
    resolved: list[ResolvedFrame] = []
    reasons: list[SkipReason | None] = []
    nested: dict[int, ResolvedFrame] = {}
    for i, frame in enumerate(run_frames):
        outcome = _resolve(
            frame,
            paths,
            symbols_by_file,
            origins,
            reader,
            working_tree or {},
            (jinja_modes, layouts),
            executing,
        )
        if changed_reason is not None and outcome in ("dirty", "edited"):
            outcome = changed_reason
        if not isinstance(outcome, tuple):
            reasons.append(outcome)
            continue
        path, hit = outcome
        if isinstance(hit, _Template):
            resolved.append(ResolvedFrame(i, path, None, template_line=hit.line))
            reasons.append(None)
        elif isinstance(hit, _Nested):
            nested[i] = ResolvedFrame(i, path, hit.symbol, True)
            reasons.append("nested_def")
        else:
            symbol, folded = hit
            resolved.append(ResolvedFrame(i, path, symbol, folded))
            reasons.append(None)
    return FrameResolution(tuple(resolved), tuple(reasons), nested)


def frame_paths(frames: Iterable[ProfileFrame], *, root: str) -> set[str]:
    """The repo-relative paths of the *frames* that sit under *root*.

    What a caller loads symbols for before :func:`resolve_frames`, so a
    profile with frames in thousands of runtime files reads only its own.
    """
    paths = _PathMap(root, {}, ())
    return {rel for frame in frames if (rel := paths.relative(frame.path)) is not None}


def relative_frame_paths(frames: Iterable[ProfileFrame]) -> set[str]:
    """The relative paths *frames* name, ``/``-separated and normalised.

    py-spy without ``--full-filenames`` writes each file relative to the
    ``sys.path`` entry it was imported from (``app\\work.py`` on Windows), so
    the checkout's own files and the standard library's read alike. A caller
    looks these up in the index and anchors only the indexed ones
    (:func:`anchor_relative_frames`). A path that climbs out (``..``) is none.
    Python frames only: a Rust or C++ frame's relative path is the crate's or
    build directory's, which another crate's file of the same name would match.
    """
    return {rel for frame in frames if (rel := _relative_path(frame)) is not None}


def anchor_relative_frames(
    frames: Iterable[ProfileFrame], *, root: str, indexed: Collection[str]
) -> list[ProfileFrame]:
    """*frames* with each relative Python path that is an *indexed* file put under *root*.

    The path is read from the checkout root and spelled as the index spells
    it (without case on a Windows root, like :func:`resolve_frames`). Any
    other relative path (a library's, or a repo file named from a
    subdirectory, such as ``work.py`` for ``app/work.py``) is left as it is
    and stays outside every root.

    Ceiling: the profile does not record its working directory, so a frame is
    read as relative to the checkout root; a flat-layout package profiled
    from an installed copy reads as this checkout's code. Recording with
    ``--full-filenames`` avoids the guess.
    """
    paths = _PathMap(root, dict.fromkeys(indexed, ()), ())
    base = posixpath.normpath(root.replace("\\", "/"))
    out: list[ProfileFrame] = []
    for frame in frames:
        rel = _relative_path(frame)
        hit = paths.indexed(rel) if rel is not None else None
        out.append(frame if hit is None else replace(frame, path=posixpath.join(base, hit)))
    return out


def anchor_module_frames(
    frames: Iterable[ProfileFrame], *, root: str, modules: Mapping[str, str]
) -> list[ProfileFrame]:
    """*frames* with each Go file named by its import path put under *root*.

    A Go binary built with ``-trimpath`` names a file by its module path and
    its path inside the module (``example.com/api/users/handler.go``), under
    no directory. *modules* maps each module path a ``go.mod`` of the
    repository declares (its ``go`` build units) to that module's
    repo-relative directory. A file of one of them is put under *root* in
    that directory, the longest module path deciding (a nested module owns
    its files). Any other path (the standard library, a dependency, this
    module at a released version, ``example.com/api@v1.2.0/...``) is left as
    it is and stays outside every root. The module path is the one ``go.mod``
    declares, never a suffix of it; the resolver still checks each frame's
    start line, so a frame that records none is skipped.
    """
    base = posixpath.normpath(root.replace("\\", "/"))
    longest_first = sorted(modules.items(), key=lambda item: (-len(item[0]), item[0]))
    out: list[ProfileFrame] = []
    for frame in frames:
        rel = _module_relative(frame, longest_first)
        out.append(frame if rel is None else replace(frame, path=posixpath.join(base, rel)))
    return out


def _module_relative(frame: ProfileFrame, modules: Sequence[tuple[str, str]]) -> str | None:
    """*frame*'s repo-relative path when it is a Go file named by one of *modules*' import paths."""
    path = frame.path
    if frame.language != "go" or not path or "\\" in path or "://" in path:
        return None
    if path.startswith("/") or _DRIVE_RE.match(path):
        return None
    for module, directory in modules:
        if path.startswith(module + "@"):
            return None  # this module at a released version: a dependency's copy
        if path.startswith(module + "/"):
            return _module_file(path[len(module) + 1 :], directory)
    return None


def _module_file(inner: str, directory: str) -> str | None:
    """*inner*, a path inside a module, under the module's repo-relative *directory*."""
    if "@" in inner:
        return None  # another module's copy at a version (``.../v2@v2.0.0/...``)
    inner = posixpath.normpath(inner)
    if inner in (".", "..") or inner.startswith("../"):
        return None
    return posixpath.join(directory, inner) if directory else inner


#: Directories a Python package is installed into: a copy of the code, never the checkout's.
_INSTALL_DIRS = frozenset({*PYTHON_ENV_DIRS, "dist-packages"})


def python_runtime_path(
    filename: str | None, abs_path: str | None, *, in_app: bool | None, root: str
) -> str | None:
    """The path a Python frame an error tracker reported is resolved by, or None to skip it.

    Sentry and similar trackers give a frame both an absolute ``abs_path`` and
    a ``filename`` relative to the ``sys.path`` entry it was imported from.
    A frame marked not in-app is a library's: None. So is one whose
    ``abs_path`` lies in an installed copy (``site-packages``,
    ``dist-packages``, a venv), even of this repository's own package: its
    relative name reads like a checkout file, but the code is the copy's. An
    absolute ``abs_path`` is the path, and the runtime root *root* decides
    whether it is the repository's: one outside it stays outside, never
    re-read by its relative name. Only a frame with no absolute ``abs_path``
    falls back to its relative ``filename``, and only when marked in-app, for
    :func:`anchor_relative_frames` to put under the root when the index holds
    that file. Nothing is matched by suffix.
    """
    if in_app is False:
        return None
    absolute = (abs_path or "").replace("\\", "/")
    if any(part in _INSTALL_DIRS for part in absolute.split("/")):
        return None
    if absolute.startswith("/") or _DRIVE_RE.match(absolute):
        return abs_path
    if in_app and filename and _relative_path(ProfileFrame(filename, 0, "python")) is not None:
        return filename
    return None


def app_url_path(path: str, *, root: str) -> str:
    """*path* with an ``app:///`` URL put under the runtime root *root*.

    Sentry's JavaScript SDKs (``RewriteFrames``, Node and the browser) write a
    file relative to the app's root as ``app:///<path>``: the root the code ran
    from, which *root* names. Only for a frame such an SDK reported; a
    profile never names one. A URL that climbs out, or names nothing, and
    any other path are returned as they are, and stay outside the root.
    """
    if path[:7].lower() != "app:///":
        return path
    rel = posixpath.normpath(path[len("app:///") :])
    if rel in (".", "..") or rel.startswith(("../", "/")):
        return path
    return posixpath.join(posixpath.normpath(root.replace("\\", "/")), rel)


def _relative_path(frame: ProfileFrame) -> str | None:
    if frame.language != "python":
        return None
    path = frame.path.replace("\\", "/")
    if not path or path.startswith("/") or re.match(r"[A-Za-z]:|[A-Za-z][\w+.-]*://", path):
        return None
    path = posixpath.normpath(path)
    return None if path in (".", "..") or path.startswith("../") else path


def checkout_reader(root: str | Path) -> Callable[[str], list[str] | None]:
    """A ``read_lines`` for :func:`resolve_frames` that reads files under *root*."""
    from repowise.core.analysis.security.masking import source_lines

    base = Path(root)

    def read_lines(rel: str) -> list[str] | None:
        # Split where git and compilers do: ``str.splitlines`` also breaks on a
        # form feed, which C sources hold between sections, and shifts every
        # later line off the profile's.
        try:
            return source_lines((base / rel).read_text(encoding="utf-8", errors="replace"))
        except OSError:
            return None

    return read_lines


def dirty_path_checker(root: str, dirty_paths: Collection[str]) -> Callable[[str], bool]:
    """Check repo-relative dirty paths using the resolver's platform rules."""
    return _PathMap(root, {}, dirty_paths).is_dirty


async def load_frame_symbols(
    session: Any, repository_id: str, paths: Collection[str], *, fold_case: bool = False
) -> tuple[dict[str, list[IndexedSymbol]], dict[str, str]]:
    """``symbols_by_file`` and ``origins`` for :func:`resolve_frames`, from the store.

    A path is indexed when it has a symbol or a stored health row, so a file
    indexed with no symbols still maps (to an empty list). Paths match
    exactly; with *fold_case* (a Windows checkout) a path no exact match found
    is looked up again without case, and :func:`resolve_frames` then takes the
    index's spelling.
    """
    symbols: dict[str, list[IndexedSymbol]] = {}
    origins: dict[str, str] = {}
    await _load_spans(session, repository_id, sorted(set(paths)), symbols, origins, fold=False)
    if fold_case:
        # A lower() lookup cannot use the path index, so only the misses take it.
        # A miss that folds onto a found file still looks: a second file may
        # differ from it only in case, and the resolver then reads both as ambiguous.
        missed = sorted({p.lower() for p in paths if p not in symbols})
        folded: dict[str, list[IndexedSymbol]] = {}
        folded_origins: dict[str, str] = {}
        await _load_spans(session, repository_id, missed, folded, folded_origins, fold=True)
        for path, rows in folded.items():
            symbols.setdefault(path, rows)
        for path, origin in folded_origins.items():
            origins.setdefault(path, origin)
    return symbols, origins


async def _load_spans(
    session: Any,
    repository_id: str,
    wanted: list[str],
    symbols: dict[str, list[IndexedSymbol]],
    origins: dict[str, str],
    *,
    fold: bool,
) -> None:
    from sqlalchemy import func, select

    from repowise.core.persistence.models import HealthFileMetric, WikiSymbol
    from repowise.core.workspace.repo_index import IndexedSymbol

    def match(column: Any, chunk: list[str]) -> Any:
        return (func.lower(column) if fold else column).in_(chunk)

    for i in range(0, len(wanted), 400):
        chunk = wanted[i : i + 400]
        rows = await session.execute(
            select(
                WikiSymbol.symbol_id, WikiSymbol.name, WikiSymbol.qualified_name,
                WikiSymbol.kind, WikiSymbol.file_path, WikiSymbol.start_line,
                WikiSymbol.end_line,
            ).where(WikiSymbol.repository_id == repository_id, match(WikiSymbol.file_path, chunk))
        )
        for r in rows:
            symbols.setdefault(r.file_path, []).append(
                IndexedSymbol(
                    symbol_id=r.symbol_id, name=r.name, qualified_name=r.qualified_name,
                    kind=r.kind, signature="", file_path=r.file_path,
                    start_line=r.start_line, end_line=r.end_line, visibility="",
                )
            )
        metrics = await session.execute(
            select(HealthFileMetric.file_path, HealthFileMetric.code_origin).where(
                HealthFileMetric.repository_id == repository_id,
                match(HealthFileMetric.file_path, chunk),
            )
        )
        for path, origin in metrics:
            symbols.setdefault(path, [])
            if origin:
                origins[path] = origin


def _resolve(
    frame: ProfileFrame,
    paths: _PathMap,
    symbols_by_file: Mapping[str, Sequence[IndexedSymbol]],
    origins: Mapping[str, str] | None,
    read_lines: Callable[[str], list[str] | None] | None,
    working_tree: Mapping[str, WorkingTreeFile],
    jinja: tuple[tuple[bool, ...], tuple[Layout, ...]] = ((), ALL_LAYOUTS),
    executing: bool = False,
) -> tuple[str, _Hit | _Nested | _Template] | SkipReason:
    rel = _source_path(frame, paths)
    if rel is None:
        return "outside_root"
    if frame.language not in (
        "go",
        "python",
        "javascript",
        "rust",
        "pascal",
        "c",
        "cpp",
        *_BY_NAME,
    ):
        if jinja[0] and _is_jinja_frame(frame):
            return _template(frame, rel, paths, origins, read_lines, *jinja)
        return "unsupported_language"
    # A JVM or .NET frame without a line still has its type, method and parameters;
    # a Rust one its demangled path (:func:`_rust_by_name`); a C or C++ one
    # (DWARF line 0 on optimised code) its function's declaration line.
    if (
        frame.line < 1
        and frame.language not in (*_BY_NAME, "rust")
        and not (frame.language in ("c", "cpp") and frame.start_line)
    ):
        return "bad_line"
    indexed = paths.indexed(rel)
    if indexed is not None:
        rel = indexed
    on_disk = _on_disk(frame, rel, paths, working_tree)
    if on_disk == "dirty":
        return "dirty"
    origin = (origins or {}).get(rel) or path_origin(rel)
    if origin == "generated":
        return "generated"
    if origin == "vendored":
        return "vendored"
    if indexed is None:
        return "not_indexed"
    symbols = symbols_by_file[rel] if on_disk is None else on_disk.symbols
    source = rel

    def lines() -> list[str] | None:
        return read_lines(source) if read_lines is not None else None

    outcome = _by_language(frame, rel, symbols, lines, executing)
    if isinstance(outcome, str):
        return outcome
    return (rel, outcome) if on_disk is None else _unchanged_hit(rel, outcome, on_disk)


def _by_language(
    frame: ProfileFrame,
    rel: str,
    symbols: Sequence[IndexedSymbol],
    lines: Callable[[], list[str] | None],
    executing: bool,
) -> _Hit | _Nested | SkipReason:
    """*frame* checked by its language's second signal against *symbols*, those of *rel*."""
    outcome: _Hit | _Nested | SkipReason
    if frame.language == "javascript":
        outcome = (_javascript_executing if executing else _javascript)(frame, symbols, lines)
    elif frame.language == "go":
        outcome = _go_executing(frame, symbols) if executing and frame.start_line is None else _go(frame, symbols)
    elif frame.language in _JVM:
        outcome = _jvm(frame, symbols, kotlin=rel.endswith(".kt"), lines=lines)
    elif frame.language == "csharp":
        outcome = (_csharp_executing if executing else _csharp)(frame, symbols)
    elif frame.language == "php":
        outcome = _php(frame, symbols)
    elif frame.language == "rust":
        outcome = _rust(frame, symbols, lines)
    elif frame.language == "pascal":
        outcome = _pascal(frame, symbols, lines)
    elif frame.language in ("c", "cpp"):
        outcome = _cpp(frame, symbols, lines)
    else:
        outcome = _python(frame, symbols, lines)
    return outcome


def _source_path(frame: ProfileFrame, paths: _PathMap) -> str | None:
    """The frame's repo-relative path, or None when it names no source of the
    checkout: a file outside the root, or an unsymbolized address in a shared
    library (pprof names only the library's file), even one the repo built."""
    if not frame.function and SHARED_LIBRARY_RE.search(frame.path):
        return None
    return paths.relative(frame.path)


def _on_disk(
    frame: ProfileFrame, rel: str, paths: _PathMap, working_tree: Mapping[str, WorkingTreeFile]
) -> WorkingTreeFile | Literal["dirty"] | None:
    """The on-disk parse a frame in a changed file resolves against, ``"dirty"``
    when it has none, None for a clean file. JavaScript joins by position
    alone, so its frames in a changed file never use one."""
    if not paths.is_dirty(rel):
        return None
    on_disk = working_tree.get(rel) if frame.language != "javascript" else None
    return "dirty" if on_disk is None else on_disk


def _unchanged_hit(
    rel: str, hit: _Hit | _Nested, on_disk: WorkingTreeFile
) -> tuple[str, _Hit | _Nested] | SkipReason:
    """*hit* (a symbol of the on-disk parse) as its indexed symbol, when its body is
    unchanged; for a nested frame, the function it is written in."""
    if isinstance(hit, _Nested):
        enclosing = on_disk.unchanged.get(hit.symbol.symbol_id)
        return "edited" if enclosing is None else (rel, _Nested(enclosing))
    symbol, folded = hit
    if symbol is None:
        # The module body of a changed file: nothing says it is the indexed one.
        return "dirty"
    indexed = on_disk.unchanged.get(symbol.symbol_id)
    return "edited" if indexed is None else (rel, (indexed, folded))


# -- Jinja templates -----------------------------------------------------------

#: The functions Jinja compiles a template into: the template body, a block, a
#: macro or call block, a recursive loop. Only these are read as template frames.
_JINJA_FUNCTIONS = frozenset({"root", "macro", "loop"})
_JINJA_DEBUG_RE = re.compile(r"^debug_info = '([0-9=&]*)'$", re.MULTILINE)
#: ``Template`` methods that render sync and async (``jinja2/environment.py``).
_JINJA_SYNC_RENDER = frozenset({"render", "generate", "stream"})
_JINJA_ASYNC_RENDER = frozenset({"render_async", "generate_async", "make_module_async"})
#: The extensions Jinja ships that add tags, so a template using one compiles.
_JINJA_EXTENSIONS = ("jinja2.ext.do", "jinja2.ext.loopcontrols", "jinja2.ext.i18n")


def _is_jinja_frame(frame: ProfileFrame) -> bool:
    """A frame that may be a Jinja template's: a Python profiler names a compiled
    template's code by the template's file and the compiled function's name. A
    V8 frame (a script in an HTML page) carries a column and is never one."""
    name = frame.function.rsplit(".", 1)[-1]
    return frame.column is None and (name in _JINJA_FUNCTIONS or name.startswith("block_"))


def _template(
    frame: ProfileFrame,
    rel: str,
    paths: _PathMap,
    origins: Mapping[str, str] | None,
    read_lines: Callable[[str], list[str] | None] | None,
    jinja_modes: tuple[bool, ...],
    layouts: tuple[Layout, ...],
) -> tuple[str, _Template] | SkipReason:
    """A Jinja frame joined to the template line it ran, in the one checkout file
    its path names. A template has no indexed symbols, so the file is read
    from the checkout (or the commit that ran) instead of looked up."""
    if frame.line < 1:
        return "bad_line"
    if paths.is_dirty(rel):
        return "dirty"
    origin = (origins or {}).get(rel) or path_origin(rel)
    if origin == "generated":
        return "generated"
    if origin == "vendored":
        return "vendored"
    lines = read_lines(rel) if read_lines is not None else None
    if lines is None:
        return "no_source"
    source = "\n".join(lines)
    found = {
        jinja_template_line(source, frame.function, frame.line, enable_async=m, layouts=layouts)
        for m in jinja_modes
    }
    # A run that does not show how Jinja rendered joins only where both ways agree.
    line = found.pop() if len(found) == 1 else None
    return "unmapped_template" if line is None else (rel, _Template(line))


def _jinja_modes(frames: Sequence[ProfileFrame]) -> tuple[bool, ...]:
    """How the run's Jinja rendered, from Jinja's own frames, as the
    ``enable_async`` values to compile a template with: ``(False,)`` for the
    sync API, ``(True,)`` for the async one (``render_async``,
    ``jinja2/async_utils.py``), both when the run shows neither or both (the
    two compile to different lines), and none when no Jinja frame is in the
    run at all: then no frame is read as a template's."""
    seen: set[bool] = set()
    jinja = False
    for frame in frames:
        path = frame.path.replace("\\", "/")
        if "jinja2/" not in path:
            continue
        jinja = True
        if path.endswith("jinja2/async_utils.py"):
            seen.add(True)
        elif path.endswith("jinja2/environment.py"):
            name = frame.function.rsplit(".", 1)[-1]
            if name in _JINJA_SYNC_RENDER:
                seen.add(False)
            elif name in _JINJA_ASYNC_RENDER:
                seen.add(True)
    if not jinja:
        return ()
    return tuple(seen) if len(seen) == 1 else (False, True)


def jinja_template_line(
    source: str,
    function: str,
    line: int,
    *,
    enable_async: bool = False,
    layouts: tuple[Layout, ...] = ALL_LAYOUTS,
) -> int | None:
    """The line of the Jinja template *source* that compiled line *line* ran, or None.

    A profiler reads a compiled template's code object: the template's file,
    but the line of the Python Jinja generated, and the compiled function's
    name (``root``, ``block_content``, ``macro``). The template is compiled
    here (*enable_async* as the app's environment rendered: the async API
    compiles to other lines) and the line mapped back through the
    ``debug_info`` Jinja writes for its own tracebacks. Two checks first: the
    innermost compiled function holding *line* must be *function* (its
    qualified name, when the profiler wrote one), and the template line must
    be written in that function. ``trim_blocks`` and ``lstrip_blocks`` move
    compiled lines, so the line must map the same under every one of
    *layouts* (:data:`~repowise.core.jinja_setup.Layout`): the app's own
    settings where its code says them (:func:`~repowise.core.jinja_setup.run_layouts`),
    else all four, where a line near a block tag often does not agree and is
    left out.

    Ceiling: the template is compiled by the Jinja installed here with its
    built-in extensions. An app whose Jinja version lays out compiled code
    differently, whose environment changes the syntax, or whose own filter
    Jinja folds into a constant (called with constant arguments) maps to
    another line; so does a template holding a form feed or a Unicode line
    separator, which the checkout reader splits on and Jinja does not. The
    function check catches a shift across functions, not one inside a
    function. Upgrade path: record the Jinja version with the profile, then
    compile with exactly that version.
    """
    found = {
        _mapped_line(_jinja_compiled(source, enable_async, whitespace), function, line)
        for whitespace in layouts
    }
    return found.pop() if len(found) == 1 else None


def _mapped_line(compiled: _JinjaLayout | None, function: str, line: int) -> int | None:
    """:func:`jinja_template_line` against one compiled layout. The line that
    renders the parent template (``{% extends %}``) is written after the
    template's last node, so it maps to the ``extends`` line instead."""
    if compiled is None:
        return None
    functions, debug, parents = compiled
    holding = [f for f in functions if f[0] <= line <= f[1]]
    if not holding:
        return None
    start, end, name, qualified = max(holding, key=lambda f: f[0])
    if function not in (name, qualified):
        return None
    line = parents.get(line, line)
    mapped = [(t, c) for t, c in debug if start <= c <= line]
    if not mapped:
        return None
    if mapped[-1][1] == start and any(start < c <= end for _t, c in debug):
        # Only the function's own tag maps here: its setup code (resolving
        # the names it reads), which no line of its body ran. A body all on
        # the tag's line has no entry of its own, so that line is the body's.
        return None
    return mapped[-1][0]


class _AnyName(dict[str, Any]):
    """Filters or tests by any name: a template's own filters are the app's, and
    compiling needs only that one exists (its call is written the same way)."""

    def __contains__(self, key: object) -> bool:
        return True

    def __getitem__(self, key: Any) -> Any:
        return super().get(key, _app_filter)

    def get(self, key: Any, default: Any = None) -> Any:
        return super().get(key, _app_filter)


def _app_filter(*args: Any, **kwargs: Any) -> None:
    """An app's own filter or test: it raises, so Jinja never folds a call to it
    into a constant (the app's real one may not fold either)."""
    raise RuntimeError("an app filter is not called at compile time")


#: A compiled template: its functions, its ``debug_info`` pairs, and its
#: parent-render lines (:func:`_jinja_compiled`).
_JinjaLayout = tuple[list[tuple[int, int, str, str]], list[tuple[int, int]], dict[int, int]]


@functools.lru_cache(maxsize=128)
def _jinja_compiled(
    source: str, enable_async: bool, whitespace: tuple[bool, bool]
) -> _JinjaLayout | None:
    """The compiled functions (start, end, name, qualified name) of a Jinja
    template, its ``debug_info`` pairs (template line, compiled line) in
    compiled-line order, and per compiled line that renders the parent
    template the line that loaded it; None when it does not compile here."""
    try:
        import jinja2

        trim, lstrip = whitespace
        env = jinja2.Environment(
            extensions=list(_JINJA_EXTENSIONS),
            enable_async=enable_async,
            trim_blocks=trim,
            lstrip_blocks=lstrip,
        )
        env.filters = _AnyName(env.filters)
        env.tests = _AnyName(env.tests)
        code = env.compile(source, raw=True)
        tree = parse_python(code)
    except Exception:  # a template this Jinja cannot compile names no line
        return None
    found = _JINJA_DEBUG_RE.search(code)
    if found is None:
        return None
    pairs = (pair.split("=") for pair in found.group(1).split("&") if pair)
    debug = sorted(((int(t), int(c)) for t, c in pairs), key=lambda tc: tc[1])
    functions: list[tuple[int, int, str, str]] = []

    def walk(node: ast.AST, scope: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                qualified = f"{scope}.<locals>.{child.name}" if scope else child.name
                functions.append((child.lineno, child.end_lineno or child.lineno, child.name, qualified))
                walk(child, qualified)
            else:
                walk(child, scope)

    walk(tree, "")
    parents: dict[int, int] = {}
    loaded: int | None = None
    for number, text in enumerate(code.splitlines(), start=1):
        if "parent_template = environment.get_template(" in text:
            loaded = number
        elif "parent_template.root_render_func(" in text and loaded is not None:
            parents[number] = loaded
    return functions, debug, parents


# -- Go ------------------------------------------------------------------------

# Compiler-made names for a function literal inside another: ``Outer.func1``,
# ``Outer.func1.2``, ``Outer.gowrap1``, ``Outer.deferwrap1``.
_GO_CLOSURE_RE = re.compile(r"(?:\.(?:func|gowrap|deferwrap)\d+(?:\.\d+)*)+$")
_GO_TYPE_ARGS_RE = re.compile(r"\[[^\]]*\]")


def _go(frame: ProfileFrame, symbols: Sequence[IndexedSymbol]) -> _Hit | SkipReason:
    # Go frames run in functions only; a type or var span is never the answer.
    symbol = symbol_at((s for s in symbols if s.kind in _CALLABLE_KINDS), frame.line)
    name = _GO_TYPE_ARGS_RE.sub("", frame.function)
    closure = _GO_CLOSURE_RE.search(name)
    base = name[: closure.start()] if closure else name
    if symbol is None:
        # ``pkg.init`` is the initializer the compiler writes for package-level
        # vars: module body, so the file. A user ``func init()`` is ``init.0``,
        # and a method named init carries a receiver.
        package_init = re.fullmatch(r"[^.()]+\.init", base.rsplit("/", 1)[-1])
        return (None, closure is not None) if package_init else "no_span"
    if frame.start_line is None:
        return "no_second_signal"
    if symbol.start_line == frame.start_line:
        # A closure opening on its parent's first line shares its start line.
        return (symbol, closure is not None and base.rsplit(".", 1)[-1] == symbol.name)
    if (
        closure is not None
        and symbol.start_line < frame.start_line <= symbol.end_line
        and base.rsplit(".", 1)[-1] == symbol.name
    ):
        return (symbol, True)
    return "second_signal_mismatch"


def _go_executing(frame: ProfileFrame, symbols: Sequence[IndexedSymbol]) -> _Hit | SkipReason:
    """A Go frame with no start line, as an error tracker reports it: the
    innermost function holding its line, when the frame's receiver and name
    agree with it (``pkg.(*T).M``, ``pkg.T.M``, ``pkg.F``; a closure,
    ``F.func1``, folds into ``F``). The package path is not read: the file
    was placed by its path already."""
    symbol = symbol_at((s for s in symbols if s.kind in _CALLABLE_KINDS), frame.line)
    name = _GO_TYPE_ARGS_RE.sub("", frame.function)
    closure = _GO_CLOSURE_RE.search(name)
    base = name[: closure.start()] if closure else name
    if symbol is None:
        package_init = re.fullmatch(r"[^.()]+\.init", base.rsplit("/", 1)[-1])
        return (None, closure is not None) if package_init else "no_span"
    if not base:
        return "no_second_signal"
    if not _go_name_agrees(base, symbol):
        return "second_signal_mismatch"
    return (symbol, closure is not None)


def _go_name_agrees(name: str, symbol: IndexedSymbol) -> bool:
    """Whether Go function *name* (``path/pkg.(*T).M``) names *symbol*: its
    receiver type and name for a method, its name alone for a function."""
    _package, dot, member = name.rsplit("/", 1)[-1].partition(".")
    if not dot or not member:
        return False
    member = re.sub(r"^\(\*?([^()]+)\)", r"\1", member)
    # A user ``func init()`` runs as ``init.0``, ``init.1``, ... in its file.
    member = re.sub(r"^init\.\d+$", "init", member)
    owner, _, own = member.rpartition(".")
    if own != symbol.name:
        return False
    if not owner:
        return symbol.kind == "function"
    return symbol.kind == "method" and symbol.qualified_name.endswith(f".{owner}.{own}")


# -- Python --------------------------------------------------------------------

# Code objects with no def of their own: a nested scope charged to its parent.
_PY_ANONYMOUS = frozenset({"<lambda>", "<genexpr>", "<listcomp>", "<dictcomp>", "<setcomp>"})
_PY_DECORATOR_RE = re.compile(r"\s*@")
_PY_DEF_RE = re.compile(r"\s*(?:async\s+def|def|class)\b")


def _python(
    frame: ProfileFrame,
    symbols: Sequence[IndexedSymbol],
    lines: Callable[[], list[str] | None],
) -> _Hit | _Nested | SkipReason:
    name = frame.function
    if name == "<module>":
        return (None, False)
    if not name:
        return "no_second_signal"
    symbol = symbol_at(symbols, frame.line)
    # An indexed nested def: py-spy says ``f.<locals>.g``, the index ``f.g``.
    plain = name.replace(".<locals>", "")
    if symbol is not None and _qualname_tail(plain, symbol.qualified_name):
        return (symbol, False)
    decorated = _decorated(frame.line, symbols, lines)
    if decorated is not None and _qualname_tail(plain, decorated.qualified_name):
        return (decorated, False)
    outcome = _python_fold(name, symbol)
    if outcome == "second_signal_mismatch" and _python_nested(name, frame.line, symbol, lines):
        return _Nested(symbol)
    return outcome


def _python_fold(name: str, symbol: IndexedSymbol | None) -> _Hit | SkipReason:
    """A nested code object charged to the scope it runs inside, or why not."""
    scopes = _python_scopes(name)
    miss: SkipReason = "no_span" if symbol is None else "second_signal_mismatch"
    if not scopes:
        return miss
    if scopes == [""]:
        # A lambda or generator expression at module level: the file's.
        return (None, True) if symbol is None else miss
    # The innermost indexed symbol at the line must be one of the scopes the
    # frame runs inside; the nearest such scope is the one it folds into.
    if symbol is not None and any(_qualname_tail(sc, symbol.qualified_name) for sc in scopes):
        return (symbol, True)
    return miss


def _python_nested(
    name: str, line: int, symbol: IndexedSymbol | None, lines: Callable[[], list[str] | None]
) -> bool:
    """Whether a frame named only *name*, at *line*, runs a def nested in *symbol*.

    The source must hold ``def name`` (or ``async def``) on a line of *symbol*'s
    body at or above *line*, or directly below *line* when that is one of the
    def's decorators (pyinstrument and cProfile give a decorated def's first
    decorator line). The code object named *name* that runs *line* is then a def
    written inside *symbol*: *symbol* is the innermost indexed function there.
    A bare lambda or comprehension (``<lambda>``, ``<genexpr>``) has no name to
    find; its line inside *symbol*'s body places it.
    """
    if symbol is None or symbol.kind not in _CALLABLE_KINDS:
        return False
    if name in _PY_ANONYMOUS:
        # Ceiling: a lambda default on a later line of a multi-line signature
        # passes too, though the outer scope wrote it. It only ever names the
        # function as a driver when that function is above it on the stack
        # (it called its own default), so the claim stays true at run time.
        return symbol.start_line < line <= symbol.end_line
    text = lines() if name.isidentifier() else None
    if text is None or not symbol.start_line < line <= min(symbol.end_line, len(text)):
        return False
    return _def_in_body(name, line, range(symbol.start_line + 1, min(symbol.end_line, len(text)) + 1), text)


def _def_in_body(name: str, line: int, body: range, text: list[str]) -> bool:
    """Whether a line of *body* defines *name* at or above *line*, or directly below
    it when *line* is one of that def's decorators."""
    def_re = re.compile(rf"\s+(?:async\s+)?def\s+{re.escape(name)}\s*[(\[]")
    if any(n <= line and def_re.match(text[n - 1]) for n in body):
        return True
    if not _PY_DECORATOR_RE.match(text[line - 1]):
        return False
    below = next((n for n in body if n > line and _PY_DEF_RE.match(text[n - 1])), None)
    return below is not None and def_re.match(text[below - 1]) is not None


def _python_scopes(qualname: str) -> list[str]:
    """The scopes a nested code object runs inside, innermost first.

    ``A.f.<locals>.g.<locals>.h`` -> ``["A.f.g", "A.f"]``; ``A.<lambda>`` ->
    ``["A"]``; ``<genexpr>`` -> ``[""]`` (module level); empty when
    *qualname* is not nested.
    """
    parts = qualname.split(".")
    cuts = [i for i, part in enumerate(parts) if part == "<locals>"]
    if parts[-1] in _PY_ANONYMOUS and (len(parts) == 1 or parts[-2] != "<locals>"):
        cuts.append(len(parts) - 1)
    scopes = [".".join(p for p in parts[:cut] if p != "<locals>") for cut in reversed(cuts)]
    return list(dict.fromkeys(scopes))


def _decorated(
    line: int, symbols: Sequence[IndexedSymbol], lines: Callable[[], list[str] | None]
) -> IndexedSymbol | None:
    """The symbol a decorator on *line* applies to, or None.

    A Python span starts at ``def``/``class``, below its decorators. The
    symbol is the nearest one opening below *line* with no symbol ending in
    between, so only more decorators (or their arguments) separate them.
    """
    text = lines()
    if text is None or line > len(text) or not _PY_DECORATOR_RE.match(text[line - 1]):
        return None
    below = [s for s in symbols if s.start_line > line]
    if not below:
        return None
    nearest = symbol_at(below, min(s.start_line for s in below))
    if nearest is None or any(line <= s.end_line < nearest.start_line for s in symbols):
        return None
    return nearest


def _qualname_tail(frame_name: str, qualified_name: str) -> bool:
    """Whether *frame_name* (``Flask.__init__``) ends *qualified_name* at a dot."""
    return qualified_name == frame_name or qualified_name.endswith("." + frame_name)


# -- Rust ----------------------------------------------------------------------

# rustc's legacy mangling ends a path in ``::h`` and 16 hex digits; v0 has no hash.
_RUST_HASH_RE = re.compile(r"::h[0-9a-f]{16}$")
# A closure, async block or async fn body: legacy ``{{closure}}``, v0 ``{closure#0}``.
_RUST_ANONYMOUS_RE = re.compile(r"::\{\{?(?:closure|async_block|async_fn|async_gen)(?:#\d+)?\}\}?$")
_RUST_QSELF_RE = re.compile(r"\s+as\s+")


def _rust_path(name: str) -> tuple[list[str], list[str], bool]:
    """A demangled Rust frame as ``(path segments, owner names, folded)``.

    The hash and any closure or async suffixes are cut (``folded`` when there
    were any), and generic arguments dropped. A qualified self
    (``<T as Trait>::m``, ``<T>::m``) gives the segments of ``T`` then ``m``,
    and owners ``T`` and ``Trait``: rust-analyzer-style indexes put a trait
    impl's method under the type, a provided method under the trait.
    """
    name = _RUST_HASH_RE.sub("", name)
    folded = False
    while (m := _RUST_ANONYMOUS_RE.search(name)) is not None:
        name, folded = name[: m.start()], True
    owners: list[str] = []
    if name.startswith("<"):
        close = _rust_matching_angle(name)
        if close < 0:
            return [], [], folded
        self_type, *trait = _rust_split_as(name[1:close])
        name = self_type + name[close + 1 :]
        owners = [p for p in (_rust_last(self_type), *map(_rust_last, trait)) if p]
    segments = [s for s in _rust_drop_generics(name).split("::") if s]
    if not owners and len(segments) >= 2:
        owners = [segments[-2]]
    return segments, owners, folded


def _rust_angle_steps(text: str) -> list[int]:
    """Angle-bracket depth after each character; the ``>`` of ``->`` does not close."""
    depth, steps = 0, []
    for i, ch in enumerate(text):
        depth += (ch == "<") - (ch == ">" and text[i - 1 : i] != "-")
        steps.append(depth)
    return steps


def _rust_split_as(qself: str) -> list[str]:
    """``T as Trait`` split at its own ``as``, not one inside ``T``'s generic arguments."""
    steps = _rust_angle_steps(qself)
    for m in _RUST_QSELF_RE.finditer(qself):
        if steps[m.start()] == 0:
            return [qself[: m.start()], qself[m.end() :]]
    return [qself]


def _rust_matching_angle(text: str) -> int:
    """The index of the ``>`` closing the ``<`` *text* opens with, or -1."""
    return next((i for i, depth in enumerate(_rust_angle_steps(text)) if depth == 0), -1)


def _rust_drop_generics(text: str) -> str:
    steps = _rust_angle_steps(text)
    return "".join(
        ch for i, ch in enumerate(text) if steps[i] == 0 and (i == 0 or steps[i - 1] == 0)
    )


def _rust_last(path: str) -> str:
    """The type a self type or trait path names: ``&mut dyn a::Tr<T>`` -> ``Tr``."""
    name = _rust_drop_generics(path).strip().lstrip("&").removeprefix("mut ").removeprefix("dyn ")
    return name.rsplit("::", 1)[-1].strip()


def _rust_agrees(symbol: IndexedSymbol, segments: list[str], owners: list[str]) -> bool:
    """Whether the frame's name is *symbol*'s: its name, and for a method its type or trait."""
    if not segments or segments[-1] != symbol.name:
        return False
    if symbol.kind != "method" or len(segments) == 1:
        return True
    parts = symbol.qualified_name.split(".")
    return len(parts) >= 2 and parts[-2] in owners


def _rust_attributed(
    line: int, symbols: Sequence[IndexedSymbol], lines: Callable[[], list[str] | None]
) -> IndexedSymbol | None:
    """The function an attribute on *line* applies to, or None.

    A Rust span starts at ``fn``, below its attributes; code an attribute
    macro writes (``#[instrument]``, ``#[tokio::main]``) runs on the
    attribute's line. The line must read ``#[``, and only attributes,
    comments or blank lines may stand between it and the nearest function
    opening below. Read from the source, not the index: an index that lost a
    function (two ``impl From<_> for T`` share one id) must not hand its
    lines to the next one. The caller still checks the name.
    """
    below = [s for s in symbols if s.start_line > line and s.kind in _CALLABLE_KINDS]
    text = lines() if below else None
    if not below or text is None or line > len(text) or not text[line - 1].lstrip().startswith("#["):
        return None
    nearest = symbol_at(below, min(s.start_line for s in below))
    if nearest is None or nearest.start_line > len(text) + 1:
        return None
    between = (t.strip() for t in text[line : nearest.start_line - 1])
    if any(_RUST_ITEM_RE.match(t) or (t and not t.startswith(("#[", "//", ")", "]")) and not _RUST_ATTR_ARGS_RE.match(t)) for t in between):
        return None
    return nearest


# A continuation line of a multi-line attribute's arguments: no item or block.
_RUST_ATTR_ARGS_RE = re.compile(r"^[^{};]*$")
# A line that opens an item: never part of an attribute.
_RUST_ITEM_RE = re.compile(r"^(?:pub\b|fn\b|struct\b|enum\b|impl\b|trait\b|mod\b|use\b|const\b|static\b|type\b|unsafe\b|async\b|extern\b|macro_rules!)")
_RUST_FN_RE = r"\bfn\s+{}\b"


def _rust_by_name(
    segments: list[str],
    owners: list[str],
    callables: Sequence[IndexedSymbol],
    lines: Callable[[], list[str] | None],
) -> IndexedSymbol | None:
    """The one function a frame with no line names, or None.

    pprof-rs writes line 0 for some inlined code. The frame joins only when
    one indexed function of the file agrees with its name and the source
    defines one ``fn`` of that name: an index that folded two
    ``impl From<_> for T`` into one id never decides which ran.
    """
    found = [s for s in callables if _rust_agrees(s, segments, owners)]
    if len(found) != 1 or (text := lines()) is None:
        return None
    pattern = re.compile(_RUST_FN_RE.format(re.escape(segments[-1])))
    return found[0] if sum(len(pattern.findall(t)) for t in text) == 1 else None


def _rust(
    frame: ProfileFrame, symbols: Sequence[IndexedSymbol], lines: Callable[[], list[str] | None]
) -> _Hit | SkipReason:
    """A Rust frame by line and demangled name (pprof-rs writes no start line).

    The innermost function or method at the line, or the function an
    attribute on the line belongs to, must carry the frame's name (and for a
    method its type or trait). A closure or async body folds into the function
    around it; one outside any function folds into the file. A frame that names
    no indexed function is never put on the file: derive and macro output on a
    type's line is ``no_span``. A frame with no line joins by name only
    (:func:`_rust_by_name`), else stays ``bad_line``.
    """
    if not frame.function:
        return "no_second_signal" if frame.line >= 1 else "bad_line"
    segments, owners, folded = _rust_path(frame.function)
    callables = [s for s in symbols if s.kind in _CALLABLE_KINDS]
    if frame.line < 1:
        named = _rust_by_name(segments, owners, callables, lines)
        return (named, folded) if named is not None else "bad_line"
    at_line = symbol_at(callables, frame.line)
    if at_line is not None and _rust_agrees(at_line, segments, owners):
        return (at_line, folded)
    # An attribute on a fn nested in another lies on the outer fn's lines.
    attributed = _rust_attributed(frame.line, symbols, lines)
    if attributed is not None and _rust_agrees(attributed, segments, owners):
        return (attributed, folded)
    if at_line is None and attributed is None:
        return (None, True) if folded else "no_span"
    return "second_signal_mismatch"


# -- JVM (Java, Kotlin) ----------------------------------------------------------

# ``pkg.Outer$Inner.method`` (``jfr print``, jfrconv ``--dot``) or
# ``pkg/Outer$Inner.method`` (async-profiler), then parameter types
# ``(Object, int[])`` or a descriptor ``(Ljava/lang/Object;[I)V``, then a line
# ``:42`` and async-profiler's frame-type mark ``_[j]`` in either order. The
# outermost class name starts upper case, as Java and Kotlin classes do; that
# keeps Go's ``main.main`` and a bare ``runtime.mallocgc`` out.
_JVM_FRAME_RE = re.compile(
    r"(?P<package>(?:[A-Za-z_$][\w$]*[./])*?)"
    r"(?P<cls>[A-Z$][\w$]*)\."
    r"(?P<method>[A-Za-z_$][\w$]*|<init>|<clinit>)"
    r"(?P<params>\([^()]*\)\S*?)?"
    r"(?::(?P<line>\d+))?(?:_\[\w+\])?(?::(?P<line2>\d+))?"
)
_JVM_PRIMITIVES = {
    "B": "byte", "C": "char", "D": "double", "F": "float",
    "I": "int", "J": "long", "S": "short", "Z": "boolean", "V": "void",
}
# async-profiler's collapsed output writes a descriptor's ``;`` as ``|``, since ``;``
# separates its frames: ``(Ljava/lang/String|I)V``.
_JVM_DESCRIPTOR_TYPE_RE = re.compile(r"\[*(?:[BCDFIJSZ]|L[^;|]+[;|])")
# javac's ``lambda$name$0`` and Kotlin's ``name$lambda$0`` (or ``name$lambda-0``).
_JVM_LAMBDA_RE = re.compile(r"lambda\$(?P<a>\w+?)\$\d+|(?P<b>\w+?)\$lambda[$-]\d+")
# In a Kotlin file also a lambda nested in a lambda, ``name$lambda$2$0``.
_KOTLIN_LAMBDA_RE = re.compile(r"lambda\$(?P<a>\w+?)\$\d+|(?P<b>\w+?)\$lambda(?:[$-]\d+)+")
# Kotlin compiles an ``internal`` member as ``name$module_name``, the module's
# name with every non-identifier character turned into ``_``.
_KOTLIN_INTERNAL_RE = re.compile(r"(?P<name>[A-Za-z_]\w*?)\$[a-z_][a-z0-9_]*")


@dataclass(frozen=True)
class JvmFrameName:
    """A JVM frame's name, split: ``com.acme`` / ``Outer$1`` / ``read`` / ``("JsonReader",)``."""

    package: tuple[str, ...]
    #: The class as the JVM names it, nested classes after ``$``: ``Outer$Inner``, ``Outer$1``.
    cls: str
    method: str
    #: Erased simple parameter types (``int[]``, ``Object``); None when the frame has none.
    params: tuple[str, ...] | None = None
    #: The line written into the name (``:42``); 0 when there is none.
    line: int = 0


def parse_jvm_frame(text: str) -> JvmFrameName | None:
    """*text* as a JVM frame name, or None when it is not one."""
    m = _JVM_FRAME_RE.fullmatch(text.strip())
    if m is None:
        return None
    package = tuple(p for p in re.split(r"[./]", m["package"]) if p)
    params = _jvm_params(m["params"]) if m["params"] else None
    return JvmFrameName(package, m["cls"], m["method"], params, int(m["line"] or m["line2"] or 0))


def _jvm_params(text: str) -> tuple[str, ...]:
    """``(Object, int[])`` or ``(Ljava/lang/Object;[I)V`` -> ``("Object", "int[]")``."""
    inner, _, returns = text[1:].partition(")")
    if returns:
        # A descriptor: the return type follows the parameters.
        out = []
        for t in _JVM_DESCRIPTOR_TYPE_RE.findall(inner):
            dims = len(t) - len(t.lstrip("["))
            t = t[dims:]
            base = _JVM_PRIMITIVES.get(t) or re.split(r"[/$]", t[1:-1])[-1]
            out.append(base + "[]" * dims)
        return tuple(out)
    return tuple(
        re.split(r"[.$]", p.strip().replace("...", "[]"))[-1] for p in inner.split(",") if p.strip()
    )


def place_jvm_frames(
    frames: Sequence[ProfileFrame], *, root: str, files: Collection[str], by_file_name: bool = False
) -> tuple[ProfileFrame, ...]:
    """*frames* with each JVM frame put on the indexed source file of its class.

    A JVM profile names classes, not files. A JVM frame whose path is empty or
    a bare file name (``Gson.java``) gets the one file in *files*
    (repo-relative) whose path ends in its package directories and outermost
    class: ``com.acme.Cache$Entry.get`` -> ``.../com/acme/Cache.java`` or
    ``.kt``, and a Kotlin file class ``UtilKt`` -> ``.../Util.kt``. A line
    written into the name (``:42``) becomes the frame's line. With no such
    file, or more than one (two modules declaring one class), the frame keeps
    its path and stays outside the checkout.

    *by_file_name* (error frames, which carry the class file's ``SourceFile``):
    a frame naming its file is placed only on a file of that name, the one in
    its package directories, so a Kotlin class in ``Rules.kt`` is found and a
    class file of the class's own name elsewhere is never taken against it.
    Profiles leave it off. Ceiling: a class outside its package directories is
    not found.
    """
    by_name: dict[str, list[str]] = {}
    for rel in files:
        by_name.setdefault(rel.rsplit("/", 1)[-1], []).append(rel)
    base = posixpath.normpath(root.replace("\\", "/")).rstrip("/")
    placed: dict[tuple[str, ...], str | None] = {}
    out: list[ProfileFrame] = []
    for frame in frames:
        name = parse_jvm_frame(frame.function) if frame.language in _JVM else None
        if name is None or "/" in frame.path.replace("\\", "/"):
            out.append(frame)
            continue
        outer = name.cls.split("$", 1)[0]
        named = frame.path if by_file_name and frame.path.endswith(JVM_SOURCE_SUFFIXES) else ""
        key = (*name.package, outer, named)
        if key not in placed:
            placed[key] = _class_file(name.package, outer, by_name, file_name=named)
        rel = placed[key]
        if rel is None:
            out.append(frame)
            continue
        language: FrameLanguage = "kotlin" if rel.endswith(".kt") else "java"
        out.append(replace(frame, path=f"{base}/{rel}", language=language, line=frame.line or name.line))
    return tuple(out)


def _class_file(
    package: tuple[str, ...], outer: str, by_name: Mapping[str, Sequence[str]], *, file_name: str = ""
) -> str | None:
    """The one maintained indexed file of class *outer* in *package*, or None;
    with *file_name*, the one file of that name in *package*."""
    stems = [outer, outer[:-2]] if outer.endswith("Kt") and len(outer) > 2 else [outer]
    tails = ["/".join((*package, stem + ext)) for stem in stems for ext in JVM_SOURCE_SUFFIXES]
    if file_name:
        tails = ["/".join((*package, file_name))]
    found = {
        rel
        for tail in tails
        for rel in by_name.get(tail.rsplit("/", 1)[-1], ())
        if (rel == tail or rel.endswith("/" + tail))
        and (package or _at_source_root(rel))
        and path_origin(rel) not in ("vendored", "generated")
    }
    return found.pop() if len(found) == 1 else None


#: Where a class in the default package can sit: a JVM source root, or the checkout's root.
_JVM_SOURCE_ROOTS = ("src/main/java", "src/main/kotlin", "src/test/java", "src/test/kotlin", "src", "java", "kotlin")


def _at_source_root(rel: str) -> bool:
    """Whether *rel* sits directly in a source root, as a default-package class's file does.

    Without a package, a file name alone would match ``com/acme/Main.java``
    for a frame of the default package's ``Main``.
    """
    parent = rel.rpartition("/")[0]
    return parent == "" or any(parent == r or parent.endswith("/" + r) for r in _JVM_SOURCE_ROOTS)


async def load_jvm_source_paths(session: Any, repository_id: str) -> list[str]:
    """The indexed ``.java`` and ``.kt`` files, for :func:`place_jvm_frames`."""
    from sqlalchemy import or_, select

    from repowise.core.persistence.models import HealthFileMetric, WikiSymbol

    paths: set[str] = set()
    for model in (WikiSymbol, HealthFileMetric):
        rows = await session.execute(
            select(model.file_path).distinct().where(
                model.repository_id == repository_id,
                or_(*(model.file_path.like(f"%{suffix}") for suffix in JVM_SOURCE_SUFFIXES)),
            )
        )
        paths.update(r[0] for r in rows)
    return sorted(paths)


@dataclass(frozen=True)
class _JvmCall:
    """What a JVM frame claims ran, in the index's terms."""

    name: JvmFrameName
    #: The class chain, local classes (``1Local``) named as the index names them.
    segments: tuple[str, ...]
    #: ``segments`` without anonymous classes (``1``, ``2``).
    named: tuple[str, ...]
    #: The id parent segment the method must sit under (``""``: a Kotlin top-level function).
    owner: str
    #: The method name to find: the class name for a constructor.
    wanted: str
    #: ``name`` in ``lambda$name$0`` (``static``, ``new`` included), or None.
    enclosing: str | None
    #: Whether the compiled parameter count is the source's (see :func:`_name_join`).
    by_count: bool

    @property
    def anonymous(self) -> bool:
        return self.segments[-1].isdigit()

    @property
    def init(self) -> bool:
        return self.name.method == "<init>"


def _jvm(
    frame: ProfileFrame,
    symbols: Sequence[IndexedSymbol],
    *,
    kotlin: bool,
    lines: Callable[[], list[str] | None],
) -> _Hit | SkipReason:
    name = parse_jvm_frame(frame.function)
    if name is None:
        return "no_second_signal"
    if _jvm_synthetic(name):
        # Compiler-made trampolines with no source of their own: the caller keeps the time.
        return "compiler_made"
    if name.method == "<clinit>":
        return (None, False)
    call = _jvm_call(name, symbols, kotlin=kotlin)
    callables = [s for s in symbols if s.kind in _CALLABLE_KINDS]
    if frame.line < 1:
        if call.enclosing is not None or call.anonymous:
            return "no_second_signal"  # only a line tells which lambda or anonymous class
        return _name_join(callables, owner=call.owner, name=call.wanted, params=name.params, by_count=call.by_count)
    symbol = symbol_at(callables, frame.line)
    if symbol is None:
        if kotlin and _past_end(frame.line, lines):
            return _kotlin_inlined(call, callables)
        return _jvm_off_method(call, frame.line, symbols, callables)
    if call.enclosing is None and not call.anonymous:
        return _jvm_method(call, symbol, callables)
    return _jvm_nested(call, symbol)


def _past_end(line: int, lines: Callable[[], list[str] | None]) -> bool:
    """Whether *line* lies past the end of the frame's file (False when it cannot be read)."""
    source = lines()
    return source is not None and line > len(source)


def _kotlin_inlined(call: _JvmCall, callables: Sequence[IndexedSymbol]) -> _Hit | SkipReason:
    """A Kotlin frame whose line lies past its file's end: code an inline function put there.

    kotlinc gives the body of an inlined call (``forEach``, ``let``, a repo
    ``inline fun``) line numbers after the caller file's last line, mapped back
    only through the class file's SMAP, which no profile carries. The frame's
    method still ran that code, so a named method joins by name, as a frame
    with no line does. A lambda or anonymous class, which only a real line
    tells apart, and a name that fits no single method are ``inlined_line``.
    """
    if call.enclosing is None and not call.anonymous:
        hit = _name_join(callables, owner=call.owner, name=call.wanted, params=call.name.params, by_count=call.by_count)
        if isinstance(hit, tuple):
            return hit
    return "inlined_line"


def _jvm_method(call: _JvmCall, symbol: IndexedSymbol, callables: Sequence[IndexedSymbol]) -> _Hit | SkipReason:
    """A named method's frame at a line *symbol* holds."""
    if symbol.name != call.wanted or _id_parent(symbol) != call.owner:
        return "second_signal_mismatch"
    # The line found the method; the frame's parameters, where it has them, must
    # agree, or a line that drifted onto a neighbouring overload would join it.
    siblings = [s for s in callables if s is not symbol and s.name == symbol.name and _id_parent(s) == call.owner]
    agree = _params_agree(symbol, call.name.params, call.by_count, siblings)
    return (symbol, False) if agree else "second_signal_mismatch"


def _jvm_synthetic(name: JvmFrameName) -> bool:
    """``access$000``, ``foo$default``, ``$values``, ``Outer$$Lambda``, a CGLIB proxy, and
    javac's access constructor ``Main(Main$1)`` (Java 10 and older), whose parameter is a marker class."""
    method = name.method
    return (
        method.startswith("access$")
        or method.endswith("$default")
        or method == "$values"
        or "" in name.cls.split("$")
        or any(p.isdigit() for p in name.params or ())
    )


def _jvm_segments(cls: str, symbols: Sequence[IndexedSymbol], *, kotlin: bool) -> tuple[str, ...]:
    """The class chain of *cls* as the index names it.

    A local class is ``Outer$1Local``: the index names it ``Local``. kotlinc
    compiles an unnamed ``companion object`` to ``Outer$Companion``, and the
    index holds its members under ``Outer``, unless ``Outer`` itself declares
    a class named ``Companion``.
    """
    segments = tuple(s if s.isdigit() else s.lstrip("0123456789") for s in cls.split("$"))
    if kotlin and len(segments) > 1 and segments[-1] == "Companion" and not any(
        s.name == "Companion" and s.kind not in _CALLABLE_KINDS and _id_parent(s) == segments[-2]
        for s in symbols
    ):
        return segments[:-1]
    return segments


def _jvm_owner(segments: tuple[str, ...], *, kotlin: bool) -> str:
    """The id parent a method must sit under: ``""`` for a Kotlin file class's top-level function."""
    owner = segments[-1]
    return "" if kotlin and len(segments) == 1 and owner.endswith("Kt") else owner


def _jvm_wanted(name: JvmFrameName, named: tuple[str, ...], symbols: Sequence[IndexedSymbol], *, kotlin: bool) -> str:
    """The method name to find: the class for a constructor, and for Kotlin an
    ``internal`` member's ``name$module`` read as ``name``, unless the file
    declares the ``$`` name itself (a backticked name)."""
    if name.method == "<init>" and named:
        return named[-1]
    internal = _KOTLIN_INTERNAL_RE.fullmatch(name.method) if kotlin else None
    if internal is None or any(s.name.strip("`") == name.method for s in symbols):
        return name.method
    return internal["name"]


def _jvm_call(name: JvmFrameName, symbols: Sequence[IndexedSymbol], *, kotlin: bool) -> _JvmCall:
    segments = _jvm_segments(name.cls, symbols, kotlin=kotlin)
    named = tuple(s for s in segments if not s.isdigit())
    lam = (_KOTLIN_LAMBDA_RE if kotlin else _JVM_LAMBDA_RE).fullmatch(name.method)
    owner = _jvm_owner(segments, kotlin=kotlin)
    init = name.method == "<init>"
    wanted = name.method if lam else _jvm_wanted(name, named, symbols, kotlin=kotlin)
    # A compiled parameter count is the source's for a Java method, and for a
    # top-level class's constructor; not for a nested class's (its outer
    # instance), an enum's (name and ordinal) or Kotlin's (an extension's receiver).
    top_class = len(segments) == 1 and any(s.name == wanted and s.kind == "class" for s in symbols)
    return _JvmCall(
        name=name,
        segments=segments,
        named=named,
        owner=owner,
        wanted=wanted,
        enclosing=(lam["a"] or lam["b"]) if lam else None,
        by_count=not kotlin and (not init or top_class),
    )


def _jvm_off_method(
    call: _JvmCall, line: int, symbols: Sequence[IndexedSymbol], callables: Sequence[IndexedSymbol]
) -> _Hit | SkipReason:
    """A JVM frame whose line no indexed method holds."""
    if call.enclosing == "static" or (call.anonymous and call.init):
        # A lambda or anonymous class in a static field: load-time code, the file's.
        return (None, True)
    if call.init:
        # A field initializer runs in the constructor, on the field's line.
        return _name_join(
            callables, owner=call.owner, name=call.wanted, params=call.name.params, by_count=call.by_count
        )
    if call.enclosing == "new":
        # A lambda in an instance field initializer folds into the constructor, when there is one.
        hit = _name_join(callables, owner=call.owner, name=call.named[-1], params=None, by_count=False)
        return (hit[0], True) if isinstance(hit, tuple) else hit
    if call.enclosing is None and (
        call.anonymous or any(s.start_line == line and s.name == call.named[-1] for s in symbols)
    ):
        # javac puts a bridge method (a generic override's erased twin) on its class's line.
        return "compiler_made"
    return "no_span"


def _jvm_nested(call: _JvmCall, symbol: IndexedSymbol) -> _Hit | SkipReason:
    """A lambda or an anonymous class's member, at a line *symbol* holds."""
    if call.enclosing is not None:
        parent = call.named[-1] if call.enclosing == "new" else call.enclosing
        if symbol.name == parent and _jvm_in_class(call.named, symbol):
            return (symbol, True)
        return "second_signal_mismatch"
    if not _jvm_in_class(call.named, symbol):
        return "second_signal_mismatch"
    # The index holds an anonymous class's methods under the method or field that
    # declares it (``create::TypeAdapter::read``). Its constructor runs where it is
    # declared, and a Kotlin lambda class (``Foo$bar$1``) is named after its
    # function: both fold into the method at the line.
    if not call.init and symbol.name == call.name.method:
        return (symbol, False)
    if call.init or (len(call.segments) > 1 and call.segments[-2] == symbol.name):
        return (symbol, True)
    # On the declaring line: a bridge javac wrote, called through the interface.
    return "compiler_made"


def _id_parent(symbol: IndexedSymbol) -> str:
    """The scope an id nests *symbol* in: ``A.java::Adapter::write#1`` -> ``Adapter``; ``""`` for none."""
    from repowise.core.ingestion.symbol_identity import id_segment_name, local_symbol_id

    segments = local_symbol_id(symbol.symbol_id).split("::")
    return id_segment_name(segments[-2]) if len(segments) > 1 else ""


def _jvm_in_class(named: Sequence[str], symbol: IndexedSymbol) -> bool:
    """Whether the frame's named classes appear, in order, in *symbol*'s qualified name."""
    parts = iter(symbol.qualified_name.split("."))
    return all(any(p == n for p in parts) for n in named)


def _name_join(
    callables: Sequence[IndexedSymbol],
    *,
    owner: str,
    name: str,
    params: Sequence[str] | None,
    by_count: bool,
) -> _Hit | SkipReason:
    """The one callable named *name* directly in *owner*, for a frame its line does not join.

    The seam for any language whose frames carry a type and a method (a JVM
    collapsed stack without lines, a .NET trace): *owner* is the innermost
    type as the id spells it (``""`` for a top-level function), *params* the
    frame's erased simple parameter types when it has them. Several
    candidates narrow by the parameter count in the id (``#2``) only with
    *by_count*, since a compiled count can differ from the source's (an inner
    class's constructor takes its outer instance, an enum's its name and
    ordinal, a Kotlin extension its receiver); then by the types the id spells
    when a count is shared (``#2(Object,Type)``), which must equal the
    frame's. Still several: ``ambiguous``; none: ``no_span``. One of several
    overloads is never picked by name alone.
    """
    from repowise.core.ingestion.symbol_identity import local_symbol_id

    # Direct members only: an anonymous class's method is ided under the method
    # that declares it (``C::m::Impl::f``), and its supertype's name is no owner.
    found = [
        s
        for s in callables
        if s.name == name and _id_parent(s) == owner and local_symbol_id(s.symbol_id).count("::") <= 1
    ]
    if len(found) == 1:
        return (found[0], False) if _params_agree(found[0], params, by_count) else "second_signal_mismatch"
    if not found:
        return "no_span"
    if params is None:
        return "ambiguous"
    left = _overloads(found, params, by_count)
    if not left:
        return "no_span"
    return (left[0], False) if len(left) == 1 else "ambiguous"


def _overloads(
    found: Sequence[IndexedSymbol], params: Sequence[str], by_count: bool
) -> list[IndexedSymbol]:
    """The overloads in *found* that fit *params*: by id count, then by the types the id spells.

    Empty when none has the frame's count; several when nothing tells them apart.
    """
    from repowise.core.ingestion.symbol_identity import overload_signature

    payloads = {s.symbol_id: overload_signature(s.symbol_id) or "" for s in found}
    # Narrow only when every member carries its count: an id without one is not an overload.
    if by_count and all(payloads[s.symbol_id][:1].isdigit() for s in found):
        found = [s for s in found if payloads[s.symbol_id].partition("(")[0] == str(len(params))]
        if len(found) <= 1:
            return list(found)
    typed = [s for s in found if _same_types(_id_types(s), params)]
    return typed if len(typed) == 1 else list(found)


def _params_agree(
    symbol: IndexedSymbol,
    params: Sequence[str] | None,
    by_count: bool,
    siblings: Sequence[IndexedSymbol] = (),
) -> bool:
    """Whether the frame's parameters fit the count and types *symbol*'s id spells.

    Where a compiled count is the source's (*by_count*), the count and any
    spelled types must equal the frame's. Where it is not (Kotlin, a nested
    class's constructor), types the compiler may spell otherwise (``T`` as
    ``Object``) cannot refute a join on their own: the frame disagrees only
    when its types differ from *symbol*'s and equal a sibling overload's.
    An id with no count says nothing, and a frame with no parameters is not checked.
    """
    from repowise.core.ingestion.symbol_identity import overload_signature

    payload = overload_signature(symbol.symbol_id)
    if params is None or not payload or not payload[:1].isdigit():
        return True
    if not by_count:
        frame = tuple(params)
        return _id_types(symbol) in (None, frame) or not any(_id_types(s) == frame for s in siblings)
    count, paren, _ = payload.partition("(")
    if int(count) != len(params):
        return False
    return not paren or _same_types(_id_types(symbol), params)


#: Kotlin's names for the JVM types a frame spells (``Int`` is ``int``).
_KOTLIN_JVM_TYPES = {
    "Int": "int", "Long": "long", "Short": "short", "Byte": "byte", "Char": "char",
    "Boolean": "boolean", "Float": "float", "Double": "double", "Any": "Object",
    "IntArray": "int[]", "LongArray": "long[]", "ByteArray": "byte[]", "CharArray": "char[]",
    "BooleanArray": "boolean[]", "DoubleArray": "double[]", "FloatArray": "float[]", "ShortArray": "short[]",
}


def _id_types(symbol: IndexedSymbol) -> tuple[str, ...] | None:
    """The parameter types *symbol*'s id spells, as a JVM frame spells them; None when it spells none."""
    from repowise.core.ingestion.symbol_identity import overload_signature

    payload = overload_signature(symbol.symbol_id) or ""
    _, paren, types = payload.partition("(")
    if not paren:
        return None
    spelled = [t for t in types.removesuffix(")").split(",") if t]
    if symbol.file_path.endswith(".kt"):
        spelled = [_KOTLIN_JVM_TYPES.get(t.rstrip("?"), t.rstrip("?")) for t in spelled]
    elif symbol.file_path.endswith(".cs"):
        spelled = [_csharp_keyword(t) for t in spelled]
    return tuple(spelled)


def _same_types(spelled: tuple[str, ...] | None, params: Sequence[str]) -> bool:
    """Whether an id's parameter types are the frame's.

    A C# id spells a generic type's arity (``Func`2``) only where two
    overloads would otherwise share an id; elsewhere ``Func`` stands for any
    arity, and a frame's ``Func`2`` matches it.
    """
    if spelled is None or len(spelled) != len(params):
        return False
    return all(
        s == p or ("`" in p and "`" not in s and s == _CLR_ARITY_RE.sub("", p))
        for s, p in zip(spelled, params, strict=True)
    )


# -- .NET (C#) -------------------------------------------------------------------

# A managed frame as dotnet-trace (TraceEvent) names it:
# ``Calc!Shop.Billing.Cart+Line.Price()``, ``Calc!Shop.Storage.Bag`1[System.Int32]..ctor()``,
# ``Calc!Shop.Billing.Cart.Total(class System.String)``. The module before ``!``
# keeps the names of other runtimes out; the parameters are always written.
_CLR_FRAME_RE = re.compile(r"(?P<module>[^!\s()]+)!(?P<name>[^()!]+?)\((?P<params>[^()]*)\)")
_CLR_ARITY_RE = re.compile(r"`\d+")
# A generic instantiation, innermost first: ``Bag`1[System.Int32]``, ``Map`2[System.__Canon,System.Int32]``.
_CLR_INSTANTIATION_RE = re.compile(r"\[[^\[\]]*\]")
# Compiler-made members: a lambda ``<Sum>b__2_0``, a local function ``<Fill>g__Weigh|1_0``.
_CLR_NESTED_METHOD_RE = re.compile(r"<(?P<enclosing>.+)>[a-z]__.*")
# A compiler-made type: an iterator or async state machine ``<Run>d__3`` (an async
# lambda's is ``<<Main>b__0_0>d``), a closure class ``<>c`` or ``<>c__DisplayClass2_0``.
_CLR_STATE_MACHINE_RE = re.compile(r"<(?P<enclosing>.+)>d(?:__\d+)?")
# The innermost ``<name>`` is the source method: a lambda inside a lambda is
# ``<<Main>b__0_0>b__0_1``, and both were written in ``Main``.
_CLR_INNERMOST_RE = re.compile(r"<(?P<enclosing>[^<>]+)>[a-z]__")


def _clr_enclosing(name: str, fallback: str) -> str:
    """The source method a compiler-made *name* was written in, else *fallback*."""
    inner = _CLR_INNERMOST_RE.search(name)
    return inner["enclosing"] if inner else fallback


_CLR_PRIMITIVES = {
    "void": "void", "bool": "bool", "char": "char", "string": "string", "object": "object",
    "int8": "sbyte", "uint8": "byte", "unsigned int8": "byte",
    "int16": "short", "uint16": "ushort", "unsigned int16": "ushort",
    "int32": "int", "uint32": "uint", "unsigned int32": "uint",
    "int64": "long", "uint64": "ulong", "unsigned int64": "ulong",
    "float32": "float", "float64": "double", "native int": "nint", "native unsigned int": "nuint",
}
# The C# keyword for a BCL type, as a source parameter spells it more often than not.
_CSHARP_KEYWORDS = {
    "String": "string", "Object": "object", "Boolean": "bool", "Char": "char",
    "SByte": "sbyte", "Byte": "byte", "Int16": "short", "UInt16": "ushort",
    "Int32": "int", "UInt32": "uint", "Int64": "long", "UInt64": "ulong",
    "Single": "float", "Double": "double", "Decimal": "decimal",
    "IntPtr": "nint", "UIntPtr": "nuint", "Void": "void",
}
_CLR_TYPE_KINDS = frozenset({"class", "struct", "interface", "enum"})


@dataclass(frozen=True)
class ClrFrameName:
    """A .NET frame's name, split: ``Shop.Billing`` / ``("Cart", "Line")`` / ``Price`` / ``()``."""

    namespace: str
    #: The declared types, outermost first, without generic arity or compiler-made types.
    types: tuple[str, ...]
    #: The method as the runtime names it: ``Total``, ``.ctor``, ``<Sum>b__2_0``, ``MoveNext``.
    method: str
    #: C# simple parameter types (``int``, ``string``, ``List`1``, ``int[]``); generic
    #: parameters stay ``!0``/``!!0``, which no source spelling equals.
    params: tuple[str, ...]
    #: The method a lambda, local function or state machine was written in, or None.
    enclosing: str | None = None
    #: The method's owner is compiler-made: a closure class ``<>c__DisplayClass2_0`` or ``<>c``.
    compiler_owner: bool = False

    @property
    def member_known(self) -> bool:
        """Whether a source member can be named for this frame.

        A static initializer (``.cctor``, or a lambda written in one) is no
        member, and neither is the constructor of a compiler-made closure
        class: it runs inside some method's body, and its name does not say which.
        """
        if ".cctor" in (self.method, self.enclosing):
            return False
        return not (self.compiler_owner and self.enclosing is None and self.method == ".ctor")

    @property
    def type_name(self) -> str:
        """The type's full name as placement keys it: ``Shop.Billing.Cart+Line``."""
        nested = "+".join(self.types)
        return f"{self.namespace}.{nested}" if self.namespace else nested

    @property
    def wanted(self) -> str:
        """The source method this frame ran in: a constructor is named after its type."""
        method = self.enclosing or self.method
        return self.types[-1] if method in (".ctor", ".cctor") else method


def parse_clr_frame(text: str) -> ClrFrameName | None:
    """*text* as a .NET frame name, or None when it is not one."""
    m = _CLR_FRAME_RE.fullmatch(text.strip())
    if m is None:
        return None
    name = m["name"]
    while _CLR_INSTANTIATION_RE.search(name):
        name = _CLR_INSTANTIATION_RE.sub("", name)
    for ctor in ("..cctor", "..ctor"):
        if name.endswith(ctor):
            owner, method = name[: -len(ctor)], ctor[1:]
            break
    else:
        cut = _clr_last_dot(name)
        if cut < 1:
            return None
        owner, method = name[:cut], name[cut + 1 :]
    segments = owner.split("+")
    namespace, _, outer = segments[0].rpartition(".")
    types: list[str] = []
    enclosing = None
    for segment in (outer, *segments[1:]):
        if segment.startswith("<"):
            machine = _CLR_STATE_MACHINE_RE.fullmatch(segment)
            enclosing = _clr_enclosing(segment, machine["enclosing"]) if machine else enclosing
        else:
            types.append(_CLR_ARITY_RE.sub("", segment))
    nested = _CLR_NESTED_METHOD_RE.fullmatch(method)
    if nested is not None:
        enclosing = _clr_enclosing(method, nested["enclosing"])
    if not types or not method:
        return None
    params = tuple(_clr_param(p) for p in _clr_split_params(m["params"]))
    return ClrFrameName(
        namespace, tuple(types), _CLR_ARITY_RE.sub("", method), params, enclosing,
        compiler_owner=segments[-1].startswith("<"),
    )


def _clr_last_dot(name: str) -> int:
    """The ``.`` before the method: the last one outside ``<...>`` (``<.cctor>b__0_0`` holds one)."""
    depth, cut = 0, -1
    for i, ch in enumerate(name):
        if ch == "<":
            depth += 1
        elif ch == ">" and depth:
            depth -= 1
        elif ch == "." and depth == 0:
            cut = i
    return cut


def _clr_split_params(text: str) -> list[str]:
    """Parameters split on the commas outside ``<...>`` and ``[...]``."""
    out: list[str] = []
    depth, start = 0, 0
    for i, ch in enumerate(text):
        if ch in "<[":
            depth += 1
        elif ch in ">]":
            depth -= 1
        elif ch == "," and depth == 0:
            out.append(text[start:i])
            start = i + 1
    out.append(text[start:])
    return [p.strip() for p in out if p.strip()]


def _clr_param(text: str) -> str:
    """``class System.String[]`` -> ``string[]``, ``valuetype System.Nullable`1<int32>`` -> ``int?``."""
    text = re.sub(r"^(?:class|valuetype)\s+", "", text.strip()).rstrip("&").strip()
    marks = ""
    while (m := re.search(r"(?:\[[^\[\]]*\]|\*)$", text)) is not None:
        marks = ("*" if m[0] == "*" else "[]") + marks
        text = text[: m.start()].rstrip()
    args = ""
    if text.endswith(">") and "<" in text:
        text, _, args = text.partition("<")
    if text in _CLR_PRIMITIVES:
        return _CLR_PRIMITIVES[text] + marks
    simple = text.rsplit(".", 1)[-1].rsplit("+", 1)[-1]
    if simple == "Nullable`1" and args:
        return _clr_param(args[:-1]) + "?" + marks
    return _csharp_keyword(simple) + marks


def _csharp_keyword(spelled: str) -> str:
    """``Int32[]`` -> ``int[]``: a BCL type a C# id or frame spells, as its keyword."""
    base = spelled.rstrip("[]*?")
    return _CSHARP_KEYWORDS.get(base, base) + spelled[len(base) :]


def place_clr_frames(
    frames: Sequence[ProfileFrame], *, root: str, symbols_by_file: Mapping[str, Sequence[IndexedSymbol]]
) -> tuple[ProfileFrame, ...]:
    """*frames* with each .NET frame put on the indexed ``.cs`` file that declares its type.

    A ``dotnet-trace`` export names types, not files, and a C# namespace need
    not follow the directories, so the type's file is found from the index:
    *symbols_by_file* holds each ``.cs`` file's namespaces, types and
    callables (:func:`load_clr_symbols`). A type's full name is its enclosing
    namespaces (block or file-scoped) and types, by span: ``Shop.Billing.Cart+Line``.
    A partial type declared in several files goes to the one that declares
    the frame's method; with none or several, or no such type (the
    top-level statements' ``Program``), the frame keeps its path and stays
    outside the checkout.
    """
    by_type = _clr_files_by_type(symbols_by_file)
    base = posixpath.normpath(root.replace("\\", "/")).rstrip("/")
    out: list[ProfileFrame] = []
    for frame in frames:
        name = parse_clr_frame(frame.function) if frame.language == "csharp" else None
        if name is None or "/" in frame.path.replace("\\", "/"):
            out.append(frame)
            continue
        file = _clr_type_file(name, by_type.get(name.type_name, []), symbols_by_file)
        out.append(frame if file is None else replace(frame, path=f"{base}/{file}"))
    return tuple(out)


def _clr_files_by_type(symbols_by_file: Mapping[str, Sequence[IndexedSymbol]]) -> dict[str, list[str]]:
    """Each type's full name to the checkout ``.cs`` files that declare it."""
    by_type: dict[str, list[str]] = {}
    for rel, symbols in symbols_by_file.items():
        if rel.endswith(".cs") and path_origin(rel) not in ("vendored", "generated"):
            for full in _clr_type_names(symbols):
                by_type.setdefault(full, []).append(rel)
    return by_type


def _clr_type_file(
    name: ClrFrameName, files: list[str], symbols_by_file: Mapping[str, Sequence[IndexedSymbol]]
) -> str | None:
    """The one file of *files* the frame belongs on: a partial type's goes by its method."""
    if len(files) > 1 and not name.member_known:
        # No member to look for: any file of a partial type would be a guess.
        return None
    if len(files) > 1:
        files = [
            rel for rel in files
            if any(s.kind in _CALLABLE_KINDS and s.name == name.wanted and _id_parent(s) == name.types[-1]
                   for s in symbols_by_file[rel])
        ]
    return files[0] if len(files) == 1 else None


def _clr_type_names(symbols: Sequence[IndexedSymbol]) -> list[str]:
    """The full names of the types *symbols* declare: ``Shop.Billing.Cart``, ``Shop.Billing.Cart+Line``."""
    namespaces = [s for s in symbols if s.kind == "module"]
    types = [s for s in symbols if s.kind in _CLR_TYPE_KINDS]
    out = []
    for t in types:
        # A block namespace holds the type; a file-scoped one (``namespace X;``) ends before it.
        spaces = [
            m for m in namespaces
            if (m.start_line <= t.start_line and t.end_line <= m.end_line)
            or (m.start_line == m.end_line and m.end_line < t.start_line)
        ]
        spaces.sort(key=lambda s: (s.start_line, -s.end_line))
        namespace = ".".join(m.name for m in spaces)
        nested = "+".join([*_clr_outer_types(t, types), t.name])
        out.append(f"{namespace}.{nested}" if namespace else nested)
    return out


def _clr_outer_types(t: IndexedSymbol, types: Sequence[IndexedSymbol]) -> list[str]:
    """The names of the types *t* is nested in, outermost first.

    Spans alone cannot tell ``class A { class B { } }`` from two sibling
    types on one line, so each step must also be the parent the index
    records in the qualified name (``<module>.A.B``: ``A`` holds ``B``),
    which starts with the file's dotted path (``src/Cart.cs``: ``src.Cart``).
    """
    module = posixpath.splitext(t.file_path.replace("\\", "/"))[0].replace("/", ".") + "."
    out: list[str] = []
    cur = t
    for _ in types:
        qualified = cur.qualified_name
        parts = qualified[len(module):].split(".") if qualified.startswith(module) else []
        if len(parts) < 2:
            break
        holders = [
            u for u in types
            if u is not cur and u.name == parts[-2]
            and u.start_line <= cur.start_line and cur.end_line <= u.end_line
        ]
        if not holders:
            break
        cur = max(holders, key=lambda s: (s.start_line, -s.end_line))
        out.insert(0, cur.name)
    return out


async def load_clr_symbols(session: Any, repository_id: str) -> dict[str, list[IndexedSymbol]]:
    """The indexed ``.cs`` files' namespaces, types and callables, for :func:`place_clr_frames`."""
    from sqlalchemy import select

    from repowise.core.persistence.models import WikiSymbol
    from repowise.core.workspace.repo_index import IndexedSymbol

    rows = await session.execute(
        select(
            WikiSymbol.symbol_id, WikiSymbol.name, WikiSymbol.qualified_name,
            WikiSymbol.kind, WikiSymbol.file_path, WikiSymbol.start_line,
            WikiSymbol.end_line,
        ).where(
            WikiSymbol.repository_id == repository_id,
            WikiSymbol.file_path.like("%.cs"),
            WikiSymbol.kind.in_(sorted({"module", *_CLR_TYPE_KINDS, *_CALLABLE_KINDS})),
        )
    )
    symbols: dict[str, list[IndexedSymbol]] = {}
    for r in rows:
        symbols.setdefault(r.file_path, []).append(
            IndexedSymbol(
                symbol_id=r.symbol_id, name=r.name, qualified_name=r.qualified_name,
                kind=r.kind, signature="", file_path=r.file_path,
                start_line=r.start_line, end_line=r.end_line, visibility="",
            )
        )
    return symbols


# -- PHP -----------------------------------------------------------------------

_PHP_IDENT = r"[A-Za-z_\x80-\xff][\w\x80-\xff]*"
_PHP_FRAME_RE = re.compile(
    rf"\\?(?P<qualified>{_PHP_IDENT}(?:\\{_PHP_IDENT})*)"
    rf"(?:::(?P<method>{_PHP_IDENT}))?"
)
_PHP_NAMESPACE_RE = re.compile(rf"^\s*namespace\s+\\?({_PHP_IDENT}(?:\\{_PHP_IDENT})*)\s*[;{{]", re.MULTILINE)
_PHP_GLOBAL_NAMESPACE_RE = re.compile(r"^\s*namespace\s*\{", re.MULTILINE)
_PHP_TYPE_KINDS = frozenset({"class", "interface", "trait", "enum"})


@dataclass(frozen=True)
class PhpFrameName:
    """A PHP frame's name, split: ``App\\Shop`` / ``Cart`` / ``total``.

    *class_name* is None for a plain function (``App\\render_cart``), whose
    *method* is the function's own name.
    """

    namespace: str
    class_name: str | None
    method: str

    @property
    def owner_name(self) -> str:
        """The fully qualified class or function the frame names, as written."""
        leaf = self.class_name or self.method
        return f"{self.namespace}\\{leaf}" if self.namespace else leaf


def parse_php_frame(text: str) -> PhpFrameName | None:
    """*text* as a PHP frame name, or None when it names no class or function.

    ``main()``, a closure (``{closure:...}``, ``Cart::{closure}``) and an
    anonymous class name nothing the index holds, so they read as None and
    stay unplaced, counted rather than guessed.
    """
    m = _PHP_FRAME_RE.fullmatch(text.strip())
    if m is None:
        return None
    qualified, method = m["qualified"], m["method"]
    if method is None:
        namespace, _, function = qualified.rpartition("\\")
        return PhpFrameName(namespace, None, function)
    namespace, _, class_name = qualified.rpartition("\\")
    return PhpFrameName(namespace, class_name, method)


def _php_file_namespace(lines: Sequence[str] | None) -> str | None:
    """The one namespace a PHP file's *lines* declare: ``""`` for the global one.

    None when the file cannot be read, declares several namespaces, or mixes
    a global block with a named one: which block a class sits in is then not
    knowable from the declaration alone, and guessing would misplace frames.
    """
    if lines is None:
        return None
    from repowise.core.ingestion.languages.php_same_namespace import blank_php_comments

    text = blank_php_comments("".join(lines))
    found = set(_PHP_NAMESPACE_RE.findall(text))
    if len(found) > 1 or (found and _PHP_GLOBAL_NAMESPACE_RE.search(text)):
        return None
    return found.pop() if found else ""


def place_php_frames(
    frames: Sequence[ProfileFrame],
    *,
    root: str,
    symbols_by_file: Mapping[str, Sequence[IndexedSymbol]],
    read_lines: Callable[[str], Sequence[str] | None] | None,
) -> tuple[ProfileFrame, ...]:
    """*frames* with each PHP frame put on the indexed ``.php`` file declaring its class.

    An XHProf frame names ``Namespace\\Class::method`` and no file, and the
    index does not store a PHP file's namespace, so *read_lines* reads it
    from the checkout's declaration. A frame is placed only when exactly one
    indexed file declares that fully qualified class (or, for a plain
    function, that fully qualified function); PHP names are case-insensitive,
    so the match is too, and two declarations differing only in case are
    ambiguous, not a match. Anything else keeps its path and stays outside
    the checkout, counted.
    """
    by_owner = _php_owner_files(symbols_by_file, read_lines)
    base = posixpath.normpath(root.replace("\\", "/")).rstrip("/")
    return tuple(_php_placed(frame, by_owner, base) for frame in frames)


def _php_declared_owners(namespace: str, symbols: Sequence[IndexedSymbol]) -> Iterator[str]:
    """The fully qualified names one PHP file's *symbols* declare as owners."""
    for s in symbols:
        if s.kind in _PHP_TYPE_KINDS or (s.kind == "function" and not _id_parent(s)):
            yield f"{namespace}\\{s.name}" if namespace else s.name


def _php_owner_files(
    symbols_by_file: Mapping[str, Sequence[IndexedSymbol]],
    read_lines: Callable[[str], Sequence[str] | None] | None,
) -> dict[str, set[str]]:
    """Case-folded fully qualified owner name -> the indexed files declaring it."""
    by_owner: dict[str, set[str]] = {}
    for rel, symbols in symbols_by_file.items():
        if not rel.endswith(".php") or path_origin(rel) in ("vendored", "generated"):
            continue
        namespace = _php_file_namespace(read_lines(rel) if read_lines else None)
        if namespace is None:
            continue
        for fqn in _php_declared_owners(namespace, symbols):
            by_owner.setdefault(fqn.casefold(), set()).add(rel)
    return by_owner


def _php_placed(
    frame: ProfileFrame, by_owner: Mapping[str, set[str]], base: str
) -> ProfileFrame:
    """*frame* on the one indexed file declaring its owner, else unchanged."""
    name = parse_php_frame(frame.function) if frame.language == "php" else None
    if name is None or "/" in frame.path.replace("\\", "/"):
        return frame
    files = by_owner.get(name.owner_name.casefold(), set())
    if len(files) != 1:
        return frame
    return replace(frame, path=f"{base}/{next(iter(files))}")


async def load_php_symbols(session: Any, repository_id: str) -> dict[str, list[IndexedSymbol]]:
    """The indexed ``.php`` files' types and callables, for :func:`place_php_frames`."""
    from sqlalchemy import select

    from repowise.core.persistence.models import WikiSymbol
    from repowise.core.workspace.repo_index import IndexedSymbol

    rows = await session.execute(
        select(
            WikiSymbol.symbol_id, WikiSymbol.name, WikiSymbol.qualified_name,
            WikiSymbol.kind, WikiSymbol.file_path, WikiSymbol.start_line,
            WikiSymbol.end_line,
        ).where(
            WikiSymbol.repository_id == repository_id,
            WikiSymbol.file_path.like("%.php"),
            WikiSymbol.kind.in_(sorted({*_PHP_TYPE_KINDS, *_CALLABLE_KINDS})),
        )
    )
    symbols: dict[str, list[IndexedSymbol]] = {}
    for r in rows:
        symbols.setdefault(r.file_path, []).append(
            IndexedSymbol(
                symbol_id=r.symbol_id, name=r.name, qualified_name=r.qualified_name,
                kind=r.kind, signature="", file_path=r.file_path,
                start_line=r.start_line, end_line=r.end_line, visibility="",
            )
        )
    return symbols


def _php_candidates(
    name: PhpFrameName, symbols: Sequence[IndexedSymbol]
) -> list[IndexedSymbol]:
    """The direct members of *name*'s class (or plain functions) matching it."""
    from repowise.core.ingestion.symbol_identity import local_symbol_id

    owner = (name.class_name or "").casefold()
    return [
        s
        for s in symbols
        if s.kind in _CALLABLE_KINDS
        and s.name.casefold() == name.method.casefold()
        and _id_parent(s).casefold() == owner
        and local_symbol_id(s.symbol_id).count("::") <= 1
    ]


def _php(frame: ProfileFrame, symbols: Sequence[IndexedSymbol]) -> _Hit | SkipReason:
    """A PHP frame joined by name: the one method its class declares, or its function.

    PHP has no overloads and its names are case-insensitive, so the join is
    the one direct member of the named class whose name matches in any case.
    A method the class inherits, or a trait's method the class uses, is not a
    direct member and never joins: the frame is skipped and counted, never
    put on a same-named method of another class. With a line (an Excimer
    speedscope frame), the line must lie in the method it names.
    """
    name = parse_php_frame(frame.function)
    if name is None:
        return "no_second_signal"
    found = _php_candidates(name, symbols)
    if not found:
        return "no_span"
    if frame.line >= 1:
        inside = [s for s in found if s.start_line <= frame.line <= s.end_line]
        if not inside:
            return "second_signal_mismatch"
        found = inside
    return (found[0], False) if len(found) == 1 else "ambiguous"


def _csharp(frame: ProfileFrame, symbols: Sequence[IndexedSymbol]) -> _Hit | SkipReason:
    """A .NET frame joined by name: it carries a type, a method and parameters, never a line.

    The method must be a direct member of the frame's innermost type, and an
    overload is picked by its parameters (:func:`_name_join`), never by name
    alone. A lambda, local function or iterator/async state machine is
    charged to the method it was written in. A static initializer
    (``.cctor``, or a lambda in one) and a closure class's constructor name
    no member (:attr:`ClrFrameName.member_known`): they go to the file.
    """
    name = parse_clr_frame(frame.function)
    if name is None:
        return "no_second_signal"
    if not name.member_known:
        return (None, True)
    callables = [s for s in symbols if s.kind in _CALLABLE_KINDS]
    owner = name.types[-1]
    if name.enclosing is None:
        return _name_join(callables, owner=owner, name=name.wanted, params=name.params, by_count=True)
    hit = _name_join(callables, owner=owner, name=name.wanted, params=None, by_count=True)
    return (hit[0], True) if isinstance(hit, tuple) else hit


#: A lambda or local function the compiler names after the method it is written
#: in: ``<Summarize>b__1_1``, ``<Quote>g__RateFor|0_0``.
_CLR_WRITTEN_IN_RE = re.compile(r"<(?P<enclosing>[A-Za-z_]\w*)>[bg]__")
#: An async or iterator state machine type: ``<CheckStockAsync>d__3`` (its method is ``MoveNext``).
_CLR_MACHINE_TYPE_RE = re.compile(r"<(?P<enclosing>[A-Za-z_]\w*)>d__\d+")
_CLR_IDENTIFIER_RE = re.compile(r"[A-Za-z_]\w*")


def _csharp_executing(frame: ProfileFrame, symbols: Sequence[IndexedSymbol]) -> _Hit | SkipReason:
    """A .NET frame as an error tracker reports it: a file (from the PDB) and the
    line that ran. It joins the innermost indexed callable holding the line
    when the frame's type and method name it (:func:`_clr_written`): a lambda,
    local function or async state machine folds into the method it is written
    in. Two methods of that name holding the line (overloads on one line) are
    ``ambiguous``: the frame's parameters are not read. A ``dotnet-trace``
    name (``Module!Type.Method(...)``) reads as a profile's."""
    if parse_clr_frame(frame.function) is not None:
        return _csharp(frame, symbols)
    written = _clr_written(frame.function)
    if written is None:
        return "no_second_signal"
    callables = [s for s in symbols if s.kind in _CALLABLE_KINDS]
    symbol = symbol_at(callables, frame.line)
    if symbol is None:
        return "no_span"
    owner, method, folded = written
    if symbol.name != method or not symbol.qualified_name.endswith(f".{owner}.{method}"):
        return "second_signal_mismatch"
    if any(s is not symbol and s.name == method and s.start_line <= frame.line <= s.end_line for s in callables):
        return "ambiguous"
    return (symbol, folded)


def _clr_written(text: str) -> tuple[str, str, bool] | None:
    """``(type, method, folded)`` a .NET error frame names, or None when it names
    no source method (top-level statements' ``<Main>$``, a static initializer).

    Two spellings: Sentry's (``async Task<int> InventoryService.CheckStockAsync(string sku)``,
    a lambda or local function after ``+``: ``... Summarize(string region)+(SaleLine x) => { }``)
    and the runtime's (``D1.Services.ReportService.<>c.<Summarize>b__1_1``,
    ``Coerce[T]``, ``<CheckStockAsync>d__3.MoveNext``, a nested type after a dot).
    """
    text = text.strip()
    if ".cctor" in text:
        return None
    folded = False
    if "(" in text:
        cut = text.find(")+")
        if cut >= 0:
            text, folded = text[: cut + 1], True
        head = _clr_method_head(text)
        if head is None:
            return None
        text = head
    return _clr_owner_method(_clr_no_type_args(text), folded)


def _clr_no_type_args(text: str) -> str:
    """*text* without generic arguments: ``Coerce[T]``, ``Coerce<T>``, nested ones."""
    text = re.sub(r"\[[^\[\]]*\]", "", text)
    while re.search(r"(?<=\w)<[^<>]*>", text):
        text = re.sub(r"(?<=\w)<[^<>]*>", "", text)
    return text


def _clr_owner_method(dotted: str, folded: bool) -> tuple[str, str, bool] | None:
    """``(type, method, folded)`` from a dotted runtime name, compiler-made parts read."""
    parts = dotted.replace("..ctor", ".#ctor").split(".")
    method, owners = parts[-1], parts[:-1]
    machine = _CLR_MACHINE_TYPE_RE.fullmatch(owners[-1]) if owners and method == "MoveNext" else None
    lambda_ = _CLR_WRITTEN_IN_RE.match(method)
    if machine is not None:
        method, owners = machine["enclosing"], owners[:-1]
    elif lambda_ is not None:
        method, folded = lambda_["enclosing"], True
    owners = [o for o in owners if not o.startswith("<")]  # closure classes: ``<>c``, ``<>c__DisplayClass0_0``
    if not owners:
        return None
    owner = owners[-1].rsplit("+", 1)[-1]
    method = owner if method == "#ctor" else method
    if not (_CLR_IDENTIFIER_RE.fullmatch(owner) and _CLR_IDENTIFIER_RE.fullmatch(method)):
        return None
    return owner, method, folded


def _clr_method_head(text: str) -> str | None:
    """``Type.Method`` from Sentry's ``[modifiers] ReturnType Type.Method(params)``:
    the last word before the parameter list that closes the text."""
    if not text.endswith(")"):
        return None
    depth = 0
    for i in range(len(text) - 1, -1, -1):
        depth += {")": 1, "(": -1}.get(text[i], 0)
        if depth == 0:
            return _clr_last_word(text[:i])
    return None


def _clr_last_word(head: str) -> str | None:
    """The last space-separated word of *head*, a space inside ``<...>`` kept."""
    angle, start = 0, 0
    for j, ch in enumerate(head):
        if ch == "<":
            angle += 1
        elif ch == ">" and angle:
            angle -= 1
        elif ch == " " and angle == 0:
            start = j + 1
    return head[start:] or None


# -- Pascal --------------------------------------------------------------------

# The program's main block and a unit's initialization and finalization, as
# FPC names them: ``$main``, ``$UNIT_$$_init$``, ``$UNIT_$$_finalize$``.
_PAS_BLOCK_RE = re.compile(r"\$main|\$.+_\$\$_(?:init|finalize)\$")


def _pascal(
    frame: ProfileFrame,
    symbols: Sequence[IndexedSymbol],
    lines: Callable[[], list[str] | None],
) -> _Hit | SkipReason:
    # FPC records no start line, so the second signal is the name, and Pascal
    # names have no case.
    name = frame.function.casefold()
    if not name:
        return "no_second_signal"
    symbol = symbol_at((s for s in symbols if s.kind in _CALLABLE_KINDS), frame.line)
    if symbol is None:
        return (None, False) if _PAS_BLOCK_RE.fullmatch(name) else "no_span"
    if _qualname_tail(name, symbol.qualified_name.casefold()):
        return (symbol, False)
    # A nested routine has no symbol of its own and DWARF gives its bare name:
    # only its declaration inside the symbol ties it to the symbol.
    text = lines()
    if text is None:
        return "no_source"
    declared = re.compile(rf"\s*(?:procedure|function)\s+{re.escape(name)}(?!\w)", re.IGNORECASE)
    if any(declared.match(line) for line in text[symbol.start_line : frame.line]):
        return (symbol, True)
    return "second_signal_mismatch"


# -- C and C++ -----------------------------------------------------------------

# An operator's name holds brackets the scope split must not read as nesting.
_CPP_OPERATOR_RE = re.compile(
    r"operator\s*(?:\(\)|\[\]|->\*?|<=>|<<=?|>>=?|<=?|>=?|new\b|delete\b|[^\w\s(]{1,3})"
)
_CPP_OPEN, _CPP_CLOSE = "(<[{", ")>]}"
# What GCC and Clang append to a function they clone, split or outline: an
# IPA clone (``f.isra.0``, ``f.constprop.0``, ``f.part.0``), its cold half
# (``f.cold``), an LTO-local or local alias copy, an LLVM-renamed local
# (``f.llvm.1234``), and an OpenMP region's body (``f._omp_fn.1``). The
# demangler writes a C++ clone as ``ns::f(int) [clone .isra.0]``. Every one
# runs lines of the function it is named after.
_CPP_CLONE_RE = re.compile(
    r"(?:\s*\[clone\s+\.[\w.]+\])+$"
    r"|(?:\.(?:(?:isra|constprop|part|lto_priv|llvm|_omp_fn)\.\d+|cold(?:\.\d+)?|localalias))+$"
)
# A lambda's introducer and declarator before the ``{`` that opens its body:
# ``[captures]``, then optional ``<T>`` and ``(params)``, then specifiers and
# a trailing return type.
_CPP_LAMBDA_HEAD_RE = re.compile(
    r"(?<!operator)\[[^\[\];{}]*\]\s*(?:<[^;{}]*>\s*)?(?:\([^;{}]*\)\s*)?"
    r"(?:(?:mutable|constexpr|consteval|static|noexcept(?:\([^;{}]*\))?)\s*|->[^;{}]*)*$"
)
# What may stand right before a lambda's ``[``: anything but a name, ``]`` or
# ``)``, which make it a subscript or an array (``a[3]{1, 2}``,
# ``new int[n]{}``), unless the name is a keyword that starts an expression.
_CPP_SUBSCRIPTED_RE = re.compile(r"[\w\])]$")
_CPP_EXPRESSION_KEYWORD_RE = re.compile(r"\b(?:return|co_return|co_yield|throw|else|do|case)$")
# Source the brace count cannot read: a raw string (``R"(``, ``u8R"x(``), ``#if``
# arms that may each open a brace, or a line continued with a backslash (a
# ``//`` comment that runs on into the next line).
_CPP_UNSCANNABLE_RE = re.compile(
    r'R"[^\s()\\"]{0,16}\(|^[ \t]*#[ \t]*(?:if|el)|\\[ \t]*$', re.MULTILINE
)
# A preprocessor line, blanked with the comments (``#error don't`` holds a quote).
_CPP_DIRECTIVE_RE = re.compile(r"^[ \t]*#[^\n]*", re.MULTILINE)
# A comment or a string/character literal, blanked before braces are counted.
_CPP_NOISE_RE = re.compile(r'//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'', re.DOTALL)
# The members a compiler writes for a class that declares none: constructors,
# the destructor and assignment, all named at the class's own line.
_CPP_IMPLICIT_RE = re.compile(r"~?(?P<cls>\w+)|operator=")


def _cpp_clone_base(name: str) -> tuple[str, bool]:
    """*name* without a compiler clone suffix, and whether it was an OpenMP region's body."""
    base = _CPP_CLONE_RE.sub("", name)
    return base, "._omp_fn" in name[len(base) :]


def _cpp_scopes(name: str) -> list[list[str]]:
    """``ns::Class::method`` split at its top-level ``::`` into bare names.

    Template arguments, parameters and qualifiers are cut, a leading
    return type dropped. A scope that held a parameter list is a function
    with a lambda or local class inside it, so the names start a new group
    there: ``A::f()::Local::m`` is ``[["A", "f"], ["Local", "m"]]``.
    """
    groups: list[list[str]] = [[]]
    for piece, called in _cpp_pieces(name):
        groups[-1].append(piece.strip().rsplit(" ", 1)[-1])
        if called:
            groups.append([])
    return groups


def _cpp_pieces(name: str) -> Iterator[tuple[str, bool]]:
    """Each top-level scope's text outside brackets, and whether it was called."""
    part, depth, called, i = "", 0, False, 0
    while i < len(name):
        if depth == 0 and not called and (end := _cpp_operator_end(name, i)):
            part += re.sub(r"\s+", "", name[i:end])
            i = end
            continue
        if depth == 0 and name.startswith("::", i):
            yield part, called
            part, called, i = "", False, i + 2
            continue
        depth, called, keep = _cpp_bracket(name[i], depth, called)
        if keep:
            part += name[i]
        i += 1
    yield part, False


def _cpp_operator_end(name: str, i: int) -> int | None:
    if i and (name[i - 1].isalnum() or name[i - 1] == "_"):
        return None
    m = _CPP_OPERATOR_RE.match(name, i)
    return m.end() if m else None


def _cpp_bracket(c: str, depth: int, called: bool) -> tuple[int, bool, bool]:
    """Depth and called-ness after *c*, and whether *c* is part of the name."""
    if c in _CPP_OPEN:
        return depth + 1, called or (c == "(" and depth == 0), False
    if c in _CPP_CLOSE:
        return max(depth - 1, 0), called, False
    return depth, called, depth == 0 and not called


def _cpp(
    frame: ProfileFrame,
    symbols: Sequence[IndexedSymbol],
    lines: Callable[[], list[str] | None],
) -> _Hit | SkipReason:
    """A C or C++ frame by line and demangled name (pprof with DWARF lines).

    The innermost function at the line must carry the frame's last name, and
    a method its class as the name before it; operators compare without
    spaces. Instantiations of one template share its source span, so they
    join to the one symbol. A compiler clone (``f.isra.0``, ``f.cold``) is
    its function; an OpenMP region's body (``f._omp_fn.1``) folds into it.
    A lambda, or a local class's method the index
    has no symbol for, folds into the function at its line when that is the
    function the frame names around it. An inlined lambda named only
    ``operator()`` folds into the function at its line when the source puts
    the line inside a lambda's body written in that function. A member the
    compiler wrote for a class (``Cls::Cls``, ``Cls::~Cls``,
    ``Cls::operator=``), named at the line the class itself starts on, folds
    into that class. A frame on line 0 (code the
    optimiser made) is placed by its function's declaration line, which lies
    inside the function's span.
    """
    if not frame.function:
        return "no_second_signal"
    groups = _cpp_scopes(_cpp_clone_base(frame.function)[0])
    line = frame.line if frame.line >= 1 else frame.start_line or 0
    symbol = symbol_at((s for s in symbols if s.kind in _CALLABLE_KINDS), line)
    if symbol is None:
        owner = _cpp_implicit_owner(groups[-1], frame.line, symbols, lines)
        return (owner, True) if owner is not None else "no_span"
    if _cpp_agrees(symbol, groups[-1]):
        return (symbol, _cpp_clone_base(frame.function)[1])
    folds = any(_cpp_agrees(symbol, names) for names in groups[:-1]) or _cpp_bare_lambda(
        groups, frame.line, symbol, lines
    )
    return (symbol, True) if folds else "second_signal_mismatch"


def _cpp_bare_lambda(
    groups: list[list[str]], line: int, symbol: IndexedSymbol, lines: Callable[[], list[str] | None]
) -> bool:
    """Whether a frame named only ``operator()`` is a lambda written in *symbol* (:func:`_cpp_in_lambda`)."""
    return groups == [["operator()"]] and line >= 1 and _cpp_in_lambda(lines(), symbol, line)


def _cpp_implicit_owner(
    names: list[str],
    line: int,
    symbols: Sequence[IndexedSymbol],
    lines: Callable[[], list[str] | None],
) -> IndexedSymbol | None:
    """The class a compiler-written member *names* (``Cls::Cls``, ``Cls::~Cls``,
    ``Cls::operator=``) belongs to: the innermost class or struct named ``Cls``
    holding *line*, where DWARF places the members nobody wrote, when *line* is
    that class's own head: its first line, or (after a ``template <...>`` line)
    the line whose source declares ``class Cls``."""
    cls = _cpp_member_class(names)
    if line < 1 or cls is None:
        return None
    owner = symbol_at((s for s in symbols if s.kind in ("class", "struct") and s.name == cls), line)
    if owner is None or owner.start_line == line:
        return owner
    return owner if _cpp_declares_class(lines(), line, cls) else None


def _cpp_member_class(names: list[str]) -> str | None:
    """``Cls`` when *names* is a member a compiler writes for it (``Cls::Cls``,
    ``Cls::~Cls``, ``Cls::operator=``), else None."""
    member = _CPP_IMPLICIT_RE.fullmatch(names[-1])
    if len(names) < 2 or member is None:
        return None
    return names[-2] if member["cls"] in (None, names[-2]) else None


def _cpp_declares_class(text: list[str] | None, line: int, cls: str) -> bool:
    """Whether *line* of *text* opens the definition of class or struct *cls*
    (``class EXPORT Cls : Base {``), not a forward declaration or a pointer."""
    head = text[line - 1] if text is not None and line <= len(text) else ""
    return bool(re.match(
        rf"\s*(?:template\s*<.*>\s*)?(?:class|struct)\s+(?:\w+\s+)*{re.escape(cls)}\b(?!\s*[;*&])",
        head,
    ))


def _cpp_opens_lambda(source: str, start: int, brace: int) -> bool:
    """Whether the ``{`` at *brace* opens a lambda's body: a lambda head
    (:data:`_CPP_LAMBDA_HEAD_RE`) runs from after the last ``; { }`` up to it, and
    its ``[`` follows no name, ``]`` or ``)`` (:data:`_CPP_SUBSCRIPTED_RE`)."""
    head = _CPP_LAMBDA_HEAD_RE.search(source, start, brace)
    if head is None:
        return False
    before = source[start : head.start()].rstrip()
    return not _CPP_SUBSCRIPTED_RE.search(before) or bool(_CPP_EXPRESSION_KEYWORD_RE.search(before))


def _cpp_in_lambda(text: list[str] | None, symbol: IndexedSymbol, line: int) -> bool:
    """Whether *line* of *symbol* lies in the body of a lambda written in it: a
    lambda's ``{`` is open on that line, by the braces from the symbol's first
    line through *line*, comments, literals and directives blanked. A span with a
    raw string or ``#if`` arms is not read: no."""
    if text is None or not symbol.start_line <= line <= min(symbol.end_line, len(text)):
        return False
    before = "\n".join(text[symbol.start_line - 1 : line - 1])
    source = f"{before}\n{text[line - 1]}"
    if _CPP_UNSCANNABLE_RE.search(source):
        return False
    source = _CPP_DIRECTIVE_RE.sub(lambda m: " " * len(m[0]), source)
    source = _CPP_NOISE_RE.sub(lambda m: re.sub(r"[^\n]", " ", m[0]), source)
    return _cpp_lambda_open_from(source, len(before) + 1)


def _cpp_lambda_open_from(source: str, on_line: int) -> bool:
    """Whether a lambda's body is open at any point from *on_line* (an offset in
    *source*, already blanked) to its end, counting braces from the start."""
    open_lambdas: list[bool] = []
    start = 0
    for i, c in enumerate(source):
        if c == "{":
            open_lambdas.append(_cpp_opens_lambda(source, start, i))
        elif c == "}" and open_lambdas:
            if i >= on_line and open_lambdas[-1]:
                return True
            open_lambdas.pop()
        if c in ";{}":
            start = i + 1
        if i >= on_line and any(open_lambdas):
            return True
    return any(open_lambdas)


def _cpp_agrees(symbol: IndexedSymbol, names: list[str]) -> bool:
    if names[-1] != symbol.name.replace(" ", ""):
        return False
    if symbol.kind == "function":
        return True
    # A method needs its class: a name the split could not qualify never joins one.
    if len(names) < 2:
        return False
    # The index qualifies by path, then class: the class is the second-last part.
    owner = symbol.qualified_name.rsplit(".", 2)
    return len(owner) == 3 and owner[1] == names[-2]



# A Windows profiler's ``module!function`` (VTune and Visual Studio CSV
# through FlameGraph's collapse scripts, WPA's stack columns).
_CPP_MODULE_RE = re.compile(r"^[^\s!:()<>]+!(?=\S)")


def place_cpp_frames(
    frames: Sequence[ProfileFrame],
    *,
    root: str,
    symbols_by_file: Mapping[str, Sequence[IndexedSymbol]],
    read_lines: Callable[[str], Sequence[str] | None],
) -> tuple[ProfileFrame, ...]:
    """*frames* with each C++ frame that names no file put on its definition.

    Collapsed stacks from ``perf script`` and the Windows profilers' exports
    name ``ns::Class::method`` (or ``module!ns::Class::method``) and no file.
    The frame goes to the one indexed definition (a callable whose span holds
    a body, not just a declaration) with the frame's last name and, for a
    method, its indexed class; a lambda's or local class's frame to the
    function it is written in. The definition's first line becomes the
    frame's start line, so :func:`_cpp` checks the name again at the join.

    The index does not record namespaces, so ``std::sort`` and a repo's own
    ``sort`` share a name. A frame is placed only under a namespace the run
    shows is the repo's: one at least two indexed classes' frames sit in
    (``eng::Tree::find`` and ``eng::Grid::find`` make ``eng`` the repo's; the
    global namespace the same way, though it vouches for no named namespace),
    or one nested in such a named namespace. A
    vendored or generated copy of a definition counts toward the choice but
    is never picked, so it cannot leave the repo's copy looking unique. With no such definition or several (overloads, one
    name in two files), the frame keeps its empty path and stays outside the
    checkout. *symbols_by_file* holds the C and C++ files' types and callables
    (:func:`load_cpp_symbols`).
    """
    named: dict[int, tuple[str, list[list[str]]]] = {}
    for i, frame in enumerate(frames):
        if frame.language == "cpp" and not frame.path:
            name = _CPP_MODULE_RE.sub("", frame.function.strip())
            named[i] = (name, _cpp_scopes(name))
    wanted = {names[-1] for _, groups in named.values() for names in groups}
    defs, classes = _cpp_definitions(symbols_by_file, read_lines, wanted)
    # The innermost scope the index may hold first: a local class's method, then its function.
    picks = {
        i: pick for i, (_, groups) in named.items() if (pick := _cpp_pick(groups, defs, classes))
    }
    spaces = _cpp_repo_namespaces(picks.values())
    base = posixpath.normpath(root.replace("\\", "/")).rstrip("/")
    out = list(frames)
    for i, (space, symbol) in picks.items():
        if space in spaces or any(space[:k] in spaces for k in range(1, len(space))):
            out[i] = replace(
                frames[i], path=f"{base}/{symbol.file_path}", function=named[i][0], start_line=symbol.start_line
            )
    return tuple(out)


#: A placement: the namespaces the frame names around the definition, and the definition.
_CppPick = tuple[tuple[str, ...], "IndexedSymbol"]


def _cpp_pick(
    groups: list[list[str]], defs: Mapping[str, Sequence[IndexedSymbol]], classes: Collection[str]
) -> _CppPick | None:
    """The definition a frame's scope groups mean, innermost first.

    A local class's method (``f()::Local::m``) is taken only when it lies inside
    the definition of the function the frame names around it; otherwise the
    frame folds into that function.
    """
    outer = _cpp_definition(groups[0], defs, classes)
    if len(groups) == 1 or outer is None:
        return outer
    inner = _cpp_definition(groups[-1], defs, classes)
    if inner is not None and _cpp_inside(inner[1], outer[1]):
        return outer[0], inner[1]
    return outer


def _cpp_inside(inner: IndexedSymbol, outer: IndexedSymbol) -> bool:
    return (
        inner.file_path == outer.file_path
        and outer.start_line < inner.start_line
        and inner.end_line <= outer.end_line
    )


def _cpp_repo_namespaces(picks: Iterable[_CppPick]) -> set[tuple[str, ...]]:
    """Namespaces at least two indexed classes' placed methods sit in."""
    owners: dict[tuple[str, ...], set[str]] = {}
    for space, symbol in picks:
        if symbol.kind != "function":
            owners.setdefault(space, set()).add(_id_parent(symbol))
    return {space for space, held in owners.items() if len(held) > 1}


def _cpp_definitions(
    symbols_by_file: Mapping[str, Sequence[IndexedSymbol]],
    read_lines: Callable[[str], Sequence[str] | None],
    wanted: Collection[str],
) -> tuple[dict[str, list[IndexedSymbol]], set[str]]:
    """The *wanted* names' definitions (operators without spaces), and every type name."""
    defs: dict[str, list[IndexedSymbol]] = {}
    classes: set[str] = set()
    for rel, symbols in symbols_by_file.items():
        text: Sequence[str] | None = None
        for sym in symbols:
            if sym.kind in _CLR_TYPE_KINDS:
                classes.add(sym.name)
                continue
            key = sym.name.replace(" ", "")
            if sym.kind not in _CALLABLE_KINDS or key not in wanted:
                continue
            text = read_lines(rel) if text is None else text
            if text and _cpp_has_body(text[sym.start_line - 1 : sym.end_line], key):
                defs.setdefault(key, []).append(sym)
    return defs, classes


_CPP_PARENS_RE = re.compile(r"\([^()]*\)")


def _cpp_has_body(lines: Sequence[str], name: str) -> bool:
    """Whether a callable's lines hold a body: a ``{`` after its own parameter list.

    Read from the name's first call-shaped spelling on, so a class's brace on
    the same line as a declaration (``struct A { void f(); };``) is not a body.
    """
    text = re.sub(r"\s+", "", " ".join(lines))
    at = re.search(re.escape(name) + r"\(", text)
    if at is None:
        return False
    text = text[at.end() - 1 :]
    while (cut := _CPP_PARENS_RE.sub("", text)) != text:
        text = cut  # a default ``= {}`` argument sits inside the parentheses
    return "{" in text


def _cpp_definition(
    names: list[str], defs: Mapping[str, Sequence[IndexedSymbol]], classes: Collection[str]
) -> _CppPick | None:
    """The one definition *names* can mean, with the namespaces named around it."""
    # A free function only when the name before it is no indexed class: else it is a method.
    method = len(names) > 1 and names[-2] in classes
    fits = [
        s
        for s in defs.get(names[-1], ())
        if (s.kind == "function") != method and (not method or _cpp_agrees(s, names))
    ]
    if len(fits) != 1 or path_origin(fits[0].file_path) in ("vendored", "generated"):
        return None
    space = names[: -2 if method else -1]
    while space and space[-1] in classes:
        space = space[:-1]  # an outer class: ``eng::Splitter::Splits::fetch`` sits in ``eng``
    return tuple(space), fits[0]


async def load_cpp_symbols(session: Any, repository_id: str) -> dict[str, list[IndexedSymbol]]:
    """The indexed C and C++ files' types and callables, for :func:`place_cpp_frames`.

    Empty when the repository also indexes a language whose own frames spell
    ``a::B::c`` (Rust, Ruby, PHP): a pathless frame could then be either
    language's, and only a file says which. Ceiling: such a mixed repository
    (a gem's or crate's native extension) joins only C++ frames that carry
    their file.
    """
    from sqlalchemy import or_, select

    from repowise.core.ingestion.languages.registry import REGISTRY
    from repowise.core.persistence.models import WikiSymbol
    from repowise.core.workspace.repo_index import IndexedSymbol

    by_tag: dict[str, list[str]] = {}
    for ext, tag in REGISTRY.all_extensions().items():
        by_tag.setdefault(tag, []).append(ext)
    scoped = [e for tag in ("rust", "ruby", "php") for e in by_tag.get(tag, [])]
    other = await session.execute(
        select(WikiSymbol.symbol_id)
        .where(
            WikiSymbol.repository_id == repository_id,
            or_(*(WikiSymbol.file_path.like(f"%{ext}") for ext in scoped)),
        )
        .limit(1)
    )
    if other.first() is not None:
        return {}
    suffixes = [e for tag in ("c", "cpp") for e in by_tag.get(tag, [])]
    rows = await session.execute(
        select(
            WikiSymbol.symbol_id, WikiSymbol.name, WikiSymbol.qualified_name,
            WikiSymbol.kind, WikiSymbol.file_path, WikiSymbol.start_line,
            WikiSymbol.end_line,
        ).where(
            WikiSymbol.repository_id == repository_id,
            or_(*(WikiSymbol.file_path.like(f"%{suffix}") for suffix in suffixes)),
            WikiSymbol.kind.in_(sorted({*_CLR_TYPE_KINDS, *_CALLABLE_KINDS})),
        )
    )
    symbols: dict[str, list[IndexedSymbol]] = {}
    for r in rows:
        symbols.setdefault(r.file_path, []).append(
            IndexedSymbol(
                symbol_id=r.symbol_id, name=r.name, qualified_name=r.qualified_name,
                kind=r.kind, signature="", file_path=r.file_path,
                start_line=r.start_line, end_line=r.end_line, visibility="",
            )
        )
    return symbols

# -- JavaScript ----------------------------------------------------------------


def _javascript(
    frame: ProfileFrame,
    symbols: Sequence[IndexedSymbol],
    lines: Callable[[], list[str] | None],
) -> _Hit | SkipReason:
    if frame.column is None or frame.column < 1:
        return "no_second_signal"
    if _js_module_body(frame):
        return (None, False)
    callables = [s for s in symbols if s.kind in _CALLABLE_KINDS]
    starting = [s for s in callables if s.start_line == frame.line]
    if len(starting) > 1:
        return "ambiguous"
    text = lines()
    if text is None or frame.line > len(text):
        return "no_source"
    if starting:
        outcome = _js_starting(frame.line, frame.column, starting[0], callables, text)
    else:
        outcome = _js_fold(frame.line, callables, text, "no_span")
    if isinstance(outcome, str) and symbol_at(callables, frame.line) is None:
        return _js_wrapped(frame.line, frame.column, symbols, text) or outcome
    return outcome


#: Names an engine gives a function it has no name for.
_JS_ANONYMOUS = frozenset({"", "?", "anonymous", "<anonymous>"})
#: A binding's value that is itself a function: ``async``, then ``function`` or an arrow's parameters.
_JS_FUNCTION_VALUE = r"(?:async\s+)?(?:function\b|(?:\([^()]*\)|[A-Za-z_$][\w$]*)\s*(?::[^=]*?)?=>)"
#: What opens a function on a line: an arrow, or the ``function`` keyword.
_JS_OPENS_FUNCTION_RE = re.compile(r"=>|\bfunction\b")


def _javascript_executing(
    frame: ProfileFrame,
    symbols: Sequence[IndexedSymbol],
    lines: Callable[[], list[str] | None],
) -> _Hit | SkipReason:
    """A JavaScript frame at the position that ran (an error's stack): the
    innermost indexed function holding its line that its name names, or for
    an anonymous frame, the one function holding the line when nothing on the
    line before its column could start another (folded into it)."""
    callables = [s for s in symbols if s.kind in _CALLABLE_KINDS]
    holding = [s for s in callables if s.start_line <= frame.line <= s.end_line]
    name = _js_frame_name(frame.function)
    if name is None:
        return _js_anonymous_executing(frame, holding, lines)
    named = [s for s in holding if _js_names(frame.function, name, s)]
    if not named:
        # A function bound to a name (``const h = async () => ...``), only when no function holds it.
        named = [s for s in _js_bindings_at(symbols, frame.line, lines) if s.name == name]
    outcome = _js_named_executing(frame.line, named, holding)
    if not isinstance(outcome, tuple):
        return outcome
    if _js_opens_before(frame, outcome[0], lines):
        return "ambiguous"  # a function the index lacks opens on the line before the column
    return _js_own_position(frame, outcome, lines)


#: Tree-sitter nodes that are a JavaScript or TypeScript function of their own.
_JS_FUNCTION_NODES = frozenset(
    {
        "function_declaration",
        "generator_function_declaration",
        "function_expression",
        "function",
        "generator_function",
        "arrow_function",
        "method_definition",
    }
)


def _js_own_position(
    frame: ProfileFrame, hit: _Hit, lines: Callable[[], list[str] | None]
) -> _Hit | SkipReason:
    """*hit* when the function the parse finds running the frame's position is
    *hit*'s symbol's own: an inner ``function run()`` the index lacks, a
    callback, or a method written later on one of the symbol's lines ran it
    otherwise. Without a column, every function on the line must be the
    symbol's own or one around it. A syntax error in the symbol's lines, where
    the parse may have hidden a function, or no own function found, skips."""
    symbol = hit[0]
    text = lines()
    if symbol is None or text is None:
        return "ambiguous"
    root = _js_tree(_js_grammar(symbol.file_path), "\n".join(text))
    if root is None or _js_has_error(root, symbol.start_line - 1, symbol.end_line - 1):
        return "ambiguous"
    own = _js_own_node(root, symbol, text)
    holders = _js_holders(root, text, frame.line, frame.column)
    if own is None or holders is None:
        return "ambiguous"
    mine = any(_js_same(node, own) for node in holders)
    if mine and all(_js_same(node, own) or _js_around(node, own) for node in holders):
        return hit
    return "second_signal_mismatch"


def _js_function_node(node: Any) -> bool:
    """A function of its own: not the ``function`` keyword's token."""
    return bool(node.is_named) and node.type in _JS_FUNCTION_NODES


def _js_same(a: Any, b: Any) -> bool:
    return bool(a.start_byte == b.start_byte and a.end_byte == b.end_byte)


def _js_around(outer: Any, inner: Any) -> bool:
    return bool(outer.start_byte <= inner.start_byte and inner.end_byte <= outer.end_byte)


def _js_rows(root: Any, first: int, last: int) -> Iterator[Any]:
    """Every node any part of 0-based rows *first*..*last* lies in."""
    pending = [root]
    while pending:
        node = pending.pop()
        if node.start_point[0] <= last and first <= node.end_point[0]:
            yield node
            pending.extend(node.children)


def _js_own_node(root: Any, symbol: IndexedSymbol, text: list[str]) -> Any:
    """*symbol*'s own function node: the one outermost function starting on its
    first line, or after its decorators only, that ends inside it; None when
    none, or when two do."""
    first = symbol.start_line - 1
    last = first
    while last < len(text) - 1 and text[last].lstrip().startswith("@"):
        last += 1
    candidates = [
        node
        for node in _js_rows(root, first, last)
        if _js_function_node(node)
        and first <= node.start_point[0] <= last
        and node.end_point[0] <= symbol.end_line - 1
    ]
    # Only the outermost ones: a callback inside the symbol's own function is no rival.
    outermost = [
        node
        for node in candidates
        if not any(_js_around(other, node) and not _js_same(other, node) for other in candidates)
    ]
    # Two functions start there (a method and another object's method on one
    # line): the line does not say which one is the symbol's.
    return outermost[0] if len(outermost) == 1 else None


def _js_holders(root: Any, text: list[str], line: int, column: int | None) -> list[Any] | None:
    """The function nodes holding *line* and *column* (UTF-16 units), or
    without a column every function node any part of the line lies in."""
    if not 1 <= line <= len(text):
        return None
    if column is None or column < 1:
        return [node for node in _js_rows(root, line - 1, line - 1) if _js_function_node(node)]
    head = text[line - 1].encode("utf-16-le")[: (column - 1) * 2].decode("utf-16-le", errors="replace")
    point = (line - 1, len(head.encode("utf-8")))
    node = root.descendant_for_point_range(point, point)
    out: list[Any] = []
    while node is not None:
        if _js_function_node(node):
            out.append(node)
        node = node.parent
    return out


def _js_has_error(root: Any, first: int, last: int) -> bool:
    """Whether the parse recovered from a syntax error on 0-based rows *first*..*last*."""
    pending = [root]
    while pending:
        node = pending.pop()
        if not node.has_error or node.end_point[0] < first or last < node.start_point[0]:
            continue
        if node.is_error or node.is_missing:
            return True
        pending.extend(node.children)
    return False


def _js_grammar(path: str) -> str:
    """The tree-sitter grammar *path* is read with: TypeScript, TSX or JavaScript."""
    lower = path.lower()
    if lower.endswith(".tsx"):
        return "tsx"
    return "typescript" if lower.endswith((".ts", ".mts", ".cts")) else "javascript"


@functools.lru_cache(maxsize=8)
def _js_tree(grammar: str, source: str) -> Any:
    """*source*'s tree root under *grammar*, or None when it cannot be parsed."""
    try:
        from tree_sitter import Parser

        from repowise.core.ingestion.parser.grammars import _get_language
    except ImportError:
        return None
    language = _get_language(grammar)
    if language is None:
        return None
    return Parser(language).parse(source.encode("utf-8")).root_node


def _js_opens_before(
    frame: ProfileFrame, symbol: IndexedSymbol | None, lines: Callable[[], list[str] | None]
) -> bool:
    """Whether a function other than *symbol* opens on the frame's line before
    its column (the whole line without one): an unindexed callback, perhaps of
    the same name, may be what ran. Unreadable source reads as one."""
    text = lines()
    if text is None or frame.line > len(text):
        return True
    # V8 counts columns in UTF-16 code units.
    units = text[frame.line - 1].encode("utf-16-le")
    known = frame.column is not None and frame.column >= 1
    before = (units[: (frame.column - 1) * 2] if known else units).decode("utf-16-le", errors="replace")
    own = 1 if symbol is not None and symbol.start_line == frame.line else 0
    return len(_JS_OPENS_FUNCTION_RE.findall(before)) > own


def _js_names(function: str, name: str, symbol: IndexedSymbol) -> bool:
    """Whether a frame named *function* (last segment *name*) names *symbol*;
    ``new Cart`` names only ``Cart``'s constructor."""
    if symbol.name != name:
        return False
    if name != "constructor" or not function.strip().startswith("new "):
        return True
    cls = function.strip()[len("new ") :].strip().rsplit(".", 1)[-1]
    return symbol.qualified_name.endswith(f".{cls}.constructor") or symbol.qualified_name == f"{cls}.constructor"


def _js_named_executing(
    line: int, named: Sequence[IndexedSymbol], holding: Sequence[IndexedSymbol]
) -> _Hit | SkipReason:
    """The one function among *named* (those the frame's name names that hold
    *line*), when no other indexed function inside it holds the line."""
    if len(named) > 1:
        return "ambiguous"  # a function and a same-named one inside it, or twins
    if not named:
        return "second_signal_mismatch" if holding else "no_span"
    (symbol,) = named
    inner = [s for s in holding if s is not symbol and _js_inside(s, symbol)]
    if any(s.start_line < line for s in inner):
        return "second_signal_mismatch"  # the line is another indexed function's body
    if inner:
        return "ambiguous"  # a function starting on the line: the column is not read against it
    return (symbol, False)


def _js_anonymous_executing(
    frame: ProfileFrame,
    holding: Sequence[IndexedSymbol],
    lines: Callable[[], list[str] | None],
) -> _Hit | SkipReason:
    """An anonymous frame folded into the one indexed function holding its line."""
    enclosing = symbol_at(holding, frame.line)
    if enclosing is None:
        return "no_span"
    if any(s.start_line == frame.line for s in holding):
        return "ambiguous"
    text = lines()
    if text is None or frame.line > len(text):
        return "no_source"
    if not _in_body(frame.line, enclosing, text):
        return "second_signal_mismatch"  # a signature or closing line: a callback may start there
    if _js_opens_before(frame, None, lines):
        return "ambiguous"
    return (enclosing, True)


def _js_frame_name(function: str) -> str | None:
    """The name an engine gave a JavaScript frame, its last segment, or None when anonymous.

    ``async UserService.getUser`` and ``Object.getUser [as get]`` read as
    ``getUser``; ``new Cart`` as ``constructor``; a nested name an engine
    makes up (``getUser/<``, ``<anonymous>``) as anonymous.
    """
    name = function.strip().split(" [as ", 1)[0]
    if name.startswith("async "):
        name = name[len("async ") :].strip()
    if name.startswith("new "):
        return "constructor"
    if "<" in name or "/" in name or name in _JS_ANONYMOUS:
        return None
    last = name.rsplit(".", 1)[-1]
    return None if last in _JS_ANONYMOUS else last


def _js_bindings_at(
    symbols: Sequence[IndexedSymbol], line: int, lines: Callable[[], list[str] | None]
) -> list[IndexedSymbol]:
    """The ``const``/``let``/``var`` bindings holding *line* whose first line
    opens a function: a function bound to a name, never a plain value."""
    bindings = [s for s in symbols if s.kind in _JS_BINDING_KINDS and s.start_line <= line <= s.end_line]
    text = lines() if bindings else None
    if text is None:
        return []
    return [
        s
        for s in bindings
        if s.start_line <= len(text)
        and re.match(_JS_BINDING.format(name=re.escape(s.name)) + _JS_FUNCTION_VALUE, text[s.start_line - 1])
    ]


def _js_inside(inner: IndexedSymbol, outer: IndexedSymbol) -> bool:
    """Whether *inner*'s span sits inside *outer*'s and is not the same span."""
    return (
        outer.start_line <= inner.start_line
        and inner.end_line <= outer.end_line
        and (inner.start_line, inner.end_line) != (outer.start_line, outer.end_line)
    )


def _js_module_body(frame: ProfileFrame) -> bool:
    """The CommonJS wrapper (and an ES module's top level) starts at 1:1, unnamed."""
    return frame.line == 1 and frame.column == 1 and not frame.function


def _js_starting(
    line: int,
    column: int,
    symbol: IndexedSymbol,
    callables: Sequence[IndexedSymbol],
    text: list[str],
) -> _Hit | SkipReason:
    """*symbol*, the one function starting on *line*, when the column picks it out."""
    # V8 counts columns in UTF-16 code units.
    units = text[line - 1].encode("utf-16-le")
    if (column - 1) * 2 > len(units):
        return "second_signal_mismatch"
    head = units[: (column - 1) * 2].decode("utf-16-le", errors="replace")
    if _JS_HEAD_RE.fullmatch(head):
        return (symbol, False)
    if _js_curried(head, js_tail(text, line, column, symbol.end_line, units=units), symbol):
        return (symbol, True)
    return _js_fold(line, callables, text, "second_signal_mismatch")


def _js_curried(head: str, tail: str, symbol: IndexedSymbol) -> bool:
    """Whether the function at the frame's column is the one *symbol*'s arrow
    returns on its first line: *head* is ``const name = (fn) => `` (one or more
    arrow heads, nothing else) and *tail* starts a function. Such a function
    (``catchAsync``'s ``(req, res, next) => ...``) is a closure of *symbol*, so
    it folds into it."""
    bound = re.fullmatch(
        _JS_BINDING.format(name=re.escape(symbol.name)) + _JS_CURRIED + _JS_FUNCTION_KEYWORD, head
    )
    return bound is not None and js_starts_function(tail, keyword=bound.group("fn") is not None)


def _js_wrapped(
    line: int, column: int, symbols: Sequence[IndexedSymbol], text: list[str]
) -> _Hit | None:
    """The ``const`` whose value is a call wrapping the function at *line*:*column*.

    ``const createUser = catchAsync(async (req, res) => ...)`` and
    ``export const GET = withWorkspace(async (...) => ...)`` bind the wrapper's
    result, so the index holds a variable, not a function, and the handler's
    own frames had no symbol. The frame joins that binding when its position
    is the first argument of the call that opens the binding's value (or of
    calls nested there, each the first argument of the one before) and a
    function starts there: nothing but the binding, the callees' names and
    opening parentheses stands between the declaration and the frame's
    column, so no other function can start at that position. Only a binding
    outside every indexed function is read (inside one, the frame folds into
    that function as before), and only when it is the one binding whose span
    holds the line. A function written in the handler's body (a callback it
    passes on) still has no symbol: its start is not that position.
    """
    held = [
        s for s in symbols if s.kind in _JS_BINDING_KINDS and s.start_line <= line <= s.end_line
    ]
    if len(held) != 1 or held[0].end_line > len(text):
        return None
    (binding,) = held
    # V8 and Bun count columns in UTF-16 code units.
    units = text[line - 1].encode("utf-16-le")
    if (column - 1) * 2 > len(units):
        return None
    above = text[binding.start_line - 1 : line - 1]
    head = "\n".join([*above, units[: (column - 1) * 2].decode("utf-16-le", errors="replace")])
    bound = re.fullmatch(
        _JS_BINDING.format(name=re.escape(binding.name)) + _JS_WRAPPER_CALLS + _JS_FUNCTION_KEYWORD,
        head,
    )
    tail = js_tail(text, line, column, binding.end_line, units=units)
    if bound is None or not js_starts_function(tail, keyword=bound.group("fn") is not None):
        return None
    return (binding, False)


def js_tail(
    text: Sequence[str],
    line: int,
    column: int,
    end_line: int | None = None,
    *,
    units: bytes | None = None,
) -> str:
    """Source from 1-based *line*:*column* through *end_line* (or EOF), joined by ``\\n``."""
    raw = text[line - 1].encode("utf-16-le") if units is None else units
    first = raw[(column - 1) * 2 :].decode("utf-16-le", errors="replace")
    stop = len(text) if end_line is None else min(end_line, len(text))
    return "\n".join([first, *text[line:stop]])


def js_starts_function(tail: str, *, keyword: bool) -> bool:
    """Whether *tail* (from a frame's column on, optionally spanning lines) starts
    a function: a parameter list and a body after ``function`` (*keyword*), else an arrow."""
    if keyword:
        return tail.startswith("(") and _after_params(tail, 0, _BODY_REST_RE)
    if _BARE_ARROW_RE.match(tail):
        return True
    at = _ARROW_HEAD_RE.match(tail).end()
    return tail[at : at + 1] == "(" and _after_params(tail, at, _ARROW_REST_RE)


def _after_params(text: str, at: int, rest: re.Pattern[str]) -> bool:
    """Whether the parameter list opening at *text[at]* closes within *text*
    (which may span lines) and *rest* follows it. Ceiling: a string holding a
    parenthesis in a default value miscounts, which only ever refuses."""
    depth = 0
    for i in range(at, len(text)):
        depth += {"(": 1, ")": -1}.get(text[i], 0)
        if depth == 0:
            return rest.match(text, i + 1) is not None
    return False


def _js_fold(
    line: int,
    callables: Sequence[IndexedSymbol],
    text: list[str],
    no_enclosing: SkipReason,
) -> _Hit | SkipReason:
    """The indexed function whose body holds *line*, for a function folded into it."""
    enclosing = symbol_at(callables, line)
    if enclosing is None:
        return no_enclosing
    if _in_body(line, enclosing, text):
        return (enclosing, True)
    return "second_signal_mismatch"


def _in_body(line: int, symbol: IndexedSymbol, text: list[str]) -> bool:
    """Whether 1-based *line* is a body line of *symbol*, short of its last line.

    A function starting on the signature lines may be a default parameter,
    and one starting on the last line may follow the symbol's closing brace.
    """
    if symbol.end_line > len(text):
        return False
    first, last = body_span(text, symbol.start_line - 1, symbol.end_line - 1)
    return first + 1 <= line <= min(last + 1, symbol.end_line - 1)


def _read_once(
    read_lines: Callable[[str], Sequence[str] | None],
) -> Callable[[str], list[str] | None]:
    """*read_lines* with each file read at most once, as a list."""
    cache: dict[str, list[str] | None] = {}

    def read(rel: str) -> list[str] | None:
        if rel not in cache:
            text = read_lines(rel)
            cache[rel] = list(text) if text is not None else None
        return cache[rel]

    return read


class _PathMap:
    """Frame paths to repo-relative ones, under one root only (the runtime root).

    A Windows root compares without case, and the relative part then takes
    the index's spelling when exactly one indexed file matches it.
    """

    def __init__(
        self,
        root: str,
        symbols_by_file: Mapping[str, Sequence[IndexedSymbol]],
        dirty_paths: Collection[str],
    ) -> None:
        self._root = posixpath.normpath(root.replace("\\", "/"))
        # Windows paths (a drive, "C:" alone, or a UNC share) compare without case.
        self._fold = bool(re.match(r"[A-Za-z]:(?:/|$)", self._root)) or self._root.startswith("//")
        self._files = symbols_by_file
        self._dirty = {self._key(posixpath.normpath(p.replace("\\", "/"))) for p in dirty_paths}
        self._folded: dict[str, str | None] = {}
        if self._fold:
            for path in symbols_by_file:
                key = path.casefold()
                self._folded[key] = None if key in self._folded else path

    def _key(self, rel: str) -> str:
        return rel.casefold() if self._fold else rel

    def relative(self, raw: str) -> str | None:
        path = raw.replace("\\", "/")
        if path[:7].lower() == "file://":
            path = unquote(path[len("file://") :])
            if _DRIVE_RE.match(path[1:]):
                path = path[1:]  # file:///C:/x -> C:/x
        if not (path.startswith("/") or _DRIVE_RE.match(path)):
            return None  # relative: under no root in particular
        path = posixpath.normpath(path)
        prefix = self._root if self._root.endswith("/") else self._root + "/"
        if not self._key(path).startswith(self._key(prefix)):
            return None
        rel = path[len(prefix) :]
        # An installed Python environment inside the checkout (the app's
        # ``.venv``: :data:`~repowise.core.fs_walk.PYTHON_ENV_DIRS`) holds
        # installed dependencies, outside the repo's code as anywhere else.
        # Ceiling: ``node_modules`` stays vendored, so a Node run's no-repo-code
        # advice (written for a Python server's master) does not reach it.
        if any(self._key(part) in PYTHON_ENV_DIRS for part in rel.split("/")[:-1]):
            return None
        return rel or None

    def indexed(self, rel: str) -> str | None:
        if rel in self._files:
            return rel
        return self._folded.get(rel.casefold()) if self._fold else None

    def is_dirty(self, rel: str) -> bool:
        return self._key(posixpath.normpath(rel.replace("\\", "/"))) in self._dirty


__all__ = [
    "JVM_SOURCE_SUFFIXES",
    "ClrFrameName",
    "FrameLanguage",
    "FrameResolution",
    "JvmFrameName",
    "PhpFrameName",
    "ProfileFrame",
    "ResolvedFrame",
    "SkipReason",
    "WorkingTreeFile",
    "anchor_module_frames",
    "anchor_relative_frames",
    "app_url_path",
    "checkout_reader",
    "dirty_path_checker",
    "frame_paths",
    "load_clr_symbols",
    "load_cpp_symbols",
    "load_frame_symbols",
    "load_jvm_source_paths",
    "load_php_symbols",
    "parse_clr_frame",
    "parse_jvm_frame",
    "parse_php_frame",
    "place_clr_frames",
    "place_cpp_frames",
    "place_jvm_frames",
    "place_php_frames",
    "python_runtime_path",
    "relative_frame_paths",
    "resolve_frames",
]
