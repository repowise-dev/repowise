"""An error run joined to the indexed code, written as a ``repowise-evidence-v1`` ``error_event`` document.

The twin of :mod:`.profile_convert` for the error readers
(:mod:`.profile_formats.sentry`, :mod:`.profile_formats.otlp_json`). Readers
only normalise; everything that needs the index or a rule about precision is
here, once:

- **Series.** A run is one (workload, environment, window). A file that holds
  several is refused unless the caller names one it holds; the others are
  counted, never stored under the wrong name (design 4 rule 5).
- **Groups.** A provider's group stays one entry. Events with no provider
  group are grouped by :func:`.error_groups.fingerprint` over their raw
  frames, before any join, so a group never moves when the index does. An
  event with no in-app frame stays its own.
- **Caps before any join.** At most :data:`~.error_groups.MAX_GROUPS_PER_RUN`
  groups (most users, then most events) and
  :data:`~.error_groups.MAX_FRAMES` frames per sample, library frames dropped
  first; a frame keeps its original depth. Cuts are counted in ``skipped``.
- **Commit.** A sample joins only at a full commit SHA: OpenTelemetry's
  ``vcs.ref.head.revision``, else a release (``service.version``, Sentry's
  ``release``) that is one (:func:`repowise.core.git_sha.is_full_sha`). Any
  other release joins no frame (``release_unknown``), nor does a commit git
  cannot read here. The caller says how each commit's code compares with the
  index (:class:`CommitCode`).
- **Frames.** Only :func:`repowise.core.frame_resolver.resolve_frames`, after
  the placements a profile gets (relative Python files, JVM classes, .NET
  types, Go module paths, source maps), under the runtime root. A frame the
  provider marks not in-app is a library's and is never joined. Never a path
  suffix. A native (C, C++) frame outside the root is a library's only in an
  operating-system or C/C++ runtime module or a system or toolchain header;
  one Sentry found by scanning the stack, and every frame outward of it, is
  never joined.
- **Route.** OpenTelemetry's ``http.route`` with its method, as read. A Sentry
  transaction only when it is a path template whose dynamic segments are all
  parameters, or exactly a stored route with no parameter; anything else
  (a view name, a URL with ids) names no route.

No exception message is read or written.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import TYPE_CHECKING, Any

from repowise.core.git_sha import is_full_sha

from .format_v1 import EVIDENCE_FORMAT, EvidenceFormatError
from .profile_formats.error_run import ErrorGroup, ErrorRun, ErrorSample, RawFrame

if TYPE_CHECKING:
    from repowise.core.frame_resolver import FrameResolution, ProfileFrame
    from repowise.core.workspace.repo_index import IndexedSymbol

    from .error_groups import SampleCode

#: Languages whose frames a source map may place (a bundle's positions).
_MAPPED_LANGUAGES = frozenset({"javascript", "typescript"})
#: A Python frame the provider calls in-app whose file is an installed copy.
_INSTALLED_COPY = "installed_copy"
#: Go: frames above the runtime's ``panic`` frame ran the recovery (a deferred
#: ``recover``), not the code that panicked; looked past. Two panics on one
#: stack leave the raising frame unknown, so every frame above the first stops.
_PANIC_HANDLER = "panic_handler"
_NESTED_PANIC = "nested_panic"
#: Go: a stack with no ``panic`` frame is where the error was recorded
#: (``span.RecordError``, ``CaptureException``), not where it was made: a Go
#: error carries no stack. Its innermost repository frame stops the search.
#: sentry-go drops the runtime's frames of a recovered panic too, and a
#: deferred function that called ``recover`` then reads as the leaf, so its
#: stacks stop the same way. Ceiling: an error a deferred function records
#: while another panic unwinds reads as that panic's (upgrade path: compare
#: the recorded value with the panic's once a tracker reports both).
_CAPTURE_SITE = "capture_site"
_GO_PANIC_FUNCTIONS = frozenset({"panic", "gopanic", "runtime.gopanic"})
_LIBRARY = "library"
#: Native: a frame found by scanning the stack for return addresses (Sentry
#: ``trust: scan``) may be a stale one, and so may every frame unwound from it.
_STACK_SCAN = "unplaced"
#: Symbolicator's trusts for a frame found by scanning (plain, or guided by CFI).
_SCANNED = frozenset({"scan", "cfiscan"})
#: The operating system's and the C/C++ runtimes' modules, by stem
#: (``/usr/lib/x86_64-linux-gnu/libc.so.6`` -> ``c``, ``KERNELBASE.dll`` -> ``kernelbase``).
_NATIVE_RUNTIME_MODULES = frozenset(
    {
        "c", "m", "dl", "pthread", "rt", "stdc++", "gcc_s", "c++", "c++abi", "unwind",
        "atomic", "dyld", "objc", "ntdll", "kernel32", "kernelbase", "ucrtbase",
        "ucrtbased", "msvcrt",
    }
)  # fmt: skip
_NATIVE_RUNTIME_MODULE_RE = re.compile(
    r"ld-(?:linux|musl)\S*|libsystem_\w+\.dylib|(?:vcruntime|msvcp)\d+(?:_\w+)?\.dll",
    re.IGNORECASE,
)
#: Where an operating system keeps its own libraries (a runtime's name elsewhere,
#: ``/opt/app/libm.so``, may be the repository's own module).
_NATIVE_SYSTEM_DIRS_RE = re.compile(
    r"^(?:/lib(?:32|64)?/|/usr/lib(?:32|64)?/|/System/|/apex/|/system/|[a-z]:/windows/)",
    re.IGNORECASE,
)
#: System and toolchain header trees: standard library code the compiler inlined.
_NATIVE_HEADERS_RE = re.compile(
    r"^/usr/(?:local/)?include/|^/usr/lib/(?:gcc|llvm[^/]*)/|^/Library/Developer/"
    r"|^/Applications/Xcode[^/]*\.app/|/include/c\+\+/|/VC/Tools/MSVC/|/Windows Kits/",
    re.IGNORECASE,
)
#: Skip reasons for code nobody here maintains: never joined, looked past.
_UNMAINTAINED = frozenset({"vendored", "generated", "compiler_made"})
_HTTP_METHODS = frozenset(
    {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "TRACE", "CONNECT"}
)
_TOOLS = {"sentry-event": "sentry", "sentry-issues": "sentry", "otlp-json": "opentelemetry"}


@dataclass(frozen=True)
class CommitCode:
    """How the code at one sample commit compares with the indexed code
    (*check*, the rule ingest re-applies: a refused commit joins no frame, a
    changed file none of its frames), and a reader of that commit's lines.
    *from_disk* collects the files that reader took from disk because git does
    not hold them at the commit (a build's bundle and map); *at_head* says the
    commit is the checkout's, whose build those files can be."""

    check: SampleCode
    read_lines: Callable[[str], Sequence[str] | None] | None = None
    from_disk: set[str] = field(default_factory=set)
    at_head: bool = False


@dataclass(frozen=True)
class ErrorConversion:
    """The v1 document for one run, and the run's environment when the file names one."""

    document: dict[str, Any]
    environment: str | None
    summary: dict[str, Any] = field(default_factory=dict)


# --- series, groups, caps (pure, before any join) ----------------------------


def select_series(
    run: ErrorRun, workload: str | None, environment: str | None
) -> tuple[list[ErrorGroup], str | None, dict[str, int]]:
    """The groups of the one (workload, environment) this run is, its
    environment, and how many groups belong to another. Raises when the file
    holds several and the caller names none of them."""
    groups = list(run.groups)
    cut: dict[str, int] = {}
    for attr, given, option in (
        ("workload", workload, "--workload"),
        ("environment", environment, "--environment"),
    ):
        kept = _one_series(groups, attr, given, option)
        if len(kept) < len(groups):
            cut[f"other_{attr}"] = len(groups) - len(kept)
        groups = kept
    named = {g.environment for g in groups if g.environment is not None} or {run.environment}
    return groups, (next(iter(named)) if len(named) == 1 else None), cut


def _one_series(
    groups: list[ErrorGroup], attr: str, given: str | None, option: str
) -> list[ErrorGroup]:
    """*groups* of the one *attr* value the run is (*given* when the file holds several)."""
    held = sorted({v for g in groups if (v := getattr(g, attr)) is not None})
    if not held:
        return groups
    if len(held) > 1 and given not in held:
        raise EvidenceFormatError(
            f"the file holds errors of several {attr}s ({', '.join(held)}), and a run is one",
            f"pass {option} with one of them; add the file once per {attr}",
        )
    # One that names none is not known to be the run's: counted, never stored under it.
    chosen = given if len(held) > 1 else held[0]
    return [g for g in groups if getattr(g, attr) == chosen]


def file_workload(run: ErrorRun) -> str | None:
    """The one workload *run*'s groups name (an OpenTelemetry ``service.name``,
    a ``repowise-sentry`` export's project), which its run is stored under when
    the caller names none; None when they name none. Raises, as
    :func:`select_series` does, when they name several."""
    kept = _one_series(list(run.groups), "workload", None, "--workload")
    return next((g.workload for g in kept if g.workload is not None), run.workload)


def sample_commit(sample: ErrorSample) -> str | None:
    """The full commit SHA the sample ran, or None: a release is one only when it is a full SHA."""
    for value in (sample.revision, sample.release):
        if isinstance(value, str) and is_full_sha(value.strip().lower()):
            return value.strip().lower()
    return None


def fingerprint_frames(sample: ErrorSample, runtime_root: str) -> list[dict[str, Any]]:
    """The sample's raw frames as :func:`.error_groups.fingerprint` reads them:
    a deploy-stable path (the path under the runtime root, else Sentry's
    relative ``filename`` or ``module``), the function, the chain, and whether
    the frame is the application's (the provider's flag; unsaid, any frame not
    at a runtime or installed-package location, :func:`_library_location`). A
    native frame naming no file, module or function (an unsymbolicated
    address) tells groups apart by nothing, so it is never the application's
    here: two crashes with only such frames stay two events, not one group.
    Nor is a frame from a stack scan outward, which may be a stale address."""
    from repowise.core.frame_resolver import frame_paths

    scanned = {i for i, _ in _scanned_frames(sample.frames)}
    out: list[dict[str, Any]] = []
    for i, raw in enumerate(sample.frames):
        pf = _bare_frame(raw)
        under = frame_paths([pf], root=runtime_root) if pf.path else set()
        # Under the runtime root, the path there, so deploys agree; else Sentry's
        # ``filename``, relative to the import root already.
        path = next(iter(under)) if under else raw.path
        out.append(
            {
                "in_app": i not in scanned and _fingerprint_in_app(raw, pf),
                "path": path or raw.module,
                "function": raw.function,
                "chain": raw.chain,
            }
        )
    return out


def _fingerprint_in_app(raw: RawFrame, pf: ProfileFrame) -> bool:
    from .profile_formats.error_run import NATIVE_PLATFORMS

    named = bool(raw.path or raw.abs_path or raw.module or raw.function)
    return (named or raw.platform not in NATIVE_PLATFORMS) and (
        raw.in_app if raw.in_app is not None else not _library_location(raw, pf)
    )


def group_events(
    groups: Iterable[ErrorGroup], runtime_root: str
) -> tuple[list[tuple[ErrorGroup, str, str]], int]:
    """``(group, fingerprint, group key)`` per group: a provider's group as it
    is, events with no provider group merged by fingerprint when an in-app frame
    makes it specific, any other event its own (``event:<id>``; with no event id
    it is left out and counted, the second value)."""
    from .error_groups import fingerprint, fingerprint_key

    merged: dict[str, tuple[ErrorGroup, str]] = {}
    out: list[tuple[ErrorGroup, str, str]] = []
    dropped = 0
    for group in groups:
        frames = fingerprint_frames(group.sample, runtime_root)
        fp = fingerprint(group.type or "", frames)
        if group.provider_id is not None:
            out.append((group, fp, group.provider_id))
        elif not any(f["in_app"] for f in frames):
            if group.sample.event:
                out.append((group, fp, f"event:{group.sample.event}"))
            else:
                dropped += 1
        else:
            kept = merged.get(fp)
            merged[fp] = (group if kept is None else _merged(kept[0], group), fp)
    out.extend((g, fp, fingerprint_key(fp)) for g, fp in merged.values())
    return out, dropped


def _merged(a: ErrorGroup, b: ErrorGroup) -> ErrorGroup:
    newer = b if _after(b.sample.at, a.sample.at) else a
    seen = [t for t in (a.first_seen, b.first_seen, a.last_seen, b.last_seen) if t is not None]
    users = None if a.users is None and b.users is None else (a.users or 0) + (b.users or 0)
    return replace(
        newer,
        count=a.count + b.count,
        users=users,
        first_seen=min(seen, default=None),
        last_seen=max(seen, default=None),
    )


def _after(a: datetime | None, b: datetime | None) -> bool:
    return a is not None and (b is None or a > b)


def cap_groups(
    grouped: list[tuple[ErrorGroup, str, str]],
) -> tuple[list[tuple[ErrorGroup, str, str]], int]:
    """The groups joined (most users, then most events; no users last) and how many were cut."""
    from .error_groups import MAX_GROUPS_PER_RUN

    ranked = sorted(
        grouped,
        key=lambda t: (t[0].users is None, -(t[0].users or 0), -t[0].count, t[2], t[1]),
    )
    return ranked[:MAX_GROUPS_PER_RUN], max(0, len(ranked) - MAX_GROUPS_PER_RUN)


def cap_frames(frames: Sequence[RawFrame]) -> list[tuple[int, RawFrame]]:
    """At most :data:`~.error_groups.MAX_FRAMES` ``(depth, frame)``, in order:
    frames not marked library first, then library ones, each keeping its depth
    (its index within its chain)."""
    depths = _depths(frames)
    return [(depths[i], frames[i]) for i in _kept(frames)]


def _depths(frames: Sequence[RawFrame]) -> list[int]:
    depths: list[int] = []
    seen: dict[int, int] = {}
    for f in frames:
        depths.append(seen.get(f.chain, 0))
        seen[f.chain] = depths[-1] + 1
    return depths


def _kept(
    frames: Sequence[RawFrame], stops: Collection[int] = (), handlers: Collection[int] = ()
) -> list[int]:
    """The frames the cap keeps: library ones last, except a frame a rule stops
    at (*stops*: a Go rule, a scanned native frame), which must survive the cut
    for the stop to hold."""
    from .error_groups import MAX_FRAMES

    order = sorted(range(len(frames)), key=lambda i: _cap_rank(frames[i], i, stops, handlers))
    return sorted(order[:MAX_FRAMES])


def _cap_rank(frame: RawFrame, i: int, stops: Collection[int], handlers: Collection[int]) -> int:
    """Stops first, then frames that may raise, then libraries and the recovery."""
    if i in stops:
        return 0
    return 2 if frame.in_app is False or i in handlers else 1


def _capped_sample(frames: Sequence[RawFrame], runtime_root: str) -> _Sample:
    """*frames* capped, with the Go recovery rules read on the whole stack
    first, so a cut never hides the ``panic`` frame they turn on."""
    preset = dict(_recovery_frames(frames, runtime_root))
    preset.update(_scanned_frames(frames))
    depths = _depths(frames)
    handlers = {i for i, why in preset.items() if why == _PANIC_HANDLER}
    kept = _kept(frames, preset.keys() - handlers, handlers)
    return _Sample([(depths[i], frames[i]) for i in kept], [preset.get(i) for i in kept], [])


# --- raw frame to profile frame ----------------------------------------------


def _bare_frame(raw: RawFrame) -> ProfileFrame:
    """*raw* as a profile frame, before any path choice: what its language is."""
    from repowise.core.frame_resolver import ProfileFrame

    from .profile_formats.model import frame_language

    function = raw.function
    if (
        raw.module
        and raw.platform in ("java", "go")
        and function
        and not function.startswith(raw.module)
    ):
        function = f"{raw.module}.{function}"  # a JVM class or Go package, then the method
    path = raw.abs_path or raw.path
    if raw.platform == "java" and "/" not in raw.path:
        path = raw.path  # a bare ``Foo.java``: placed by class name
    return ProfileFrame(path, raw.line or 0, frame_language(path, function), function, raw.column)


def profile_frame(raw: RawFrame, runtime_root: str) -> ProfileFrame | str:
    """*raw* as the resolver reads it, or why it cannot be (``installed_copy``).

    A Python frame takes the path :func:`~repowise.core.frame_resolver.python_runtime_path`
    picks (an ``abs_path`` under the runtime root, else the relative
    ``filename`` of an in-app frame); every other frame its absolute path.
    """
    from repowise.core.frame_resolver import app_url_path

    pf = _bare_frame(raw)
    if pf.language != "python" and raw.platform != "python":
        # Sentry's JavaScript SDKs name a file ``app:///<path>``, under the runtime root.
        return replace(pf, path=app_url_path(pf.path, root=runtime_root))
    return _python_frame(raw, pf, runtime_root)


def _python_frame(raw: RawFrame, pf: ProfileFrame, runtime_root: str) -> ProfileFrame | str:
    from repowise.core.frame_resolver import python_runtime_path

    # A printed trace (OpenTelemetry) gives one path: an absolute one is the abs_path.
    absolute = raw.abs_path or (raw.path if _absolute(raw.path) else "")
    relative = raw.path if raw.path != absolute else ""
    if raw.in_app is None and _known_library(pf):
        return _LIBRARY
    # Unsaid and not a library's location: read as the application's, so a frame
    # that then does not join stops the search for the raising function.
    path = python_runtime_path(
        relative or None, absolute or None, in_app=raw.in_app is not False, root=runtime_root
    )
    if path is None:
        # An installed copy the provider calls the application's (this
        # repository installed as a package), or no path to read: never
        # joined, and it stops.
        return _INSTALLED_COPY if _known_library(pf) else "outside_root"
    return replace(pf, path=path, language="python")


def _absolute(path: str) -> bool:
    return PurePosixPath(path).is_absolute() or PureWindowsPath(path).is_absolute()


def _known_library(pf: ProfileFrame) -> bool:
    """A frame at a runtime or installed-package location, by its file or (with
    none) its JDK or .NET name (:func:`repowise.core.stack_trace.is_library_location`)."""
    from repowise.core.stack_trace import is_library_location

    path = pf.path.removeprefix("file://")
    if pf.language == "go" and path and not _absolute(path):
        # A relative Go name (-trimpath, or a filename alone) is a library only
        # with a dependency's @version: the standard library's and the app's
        # read alike, so either stops rather than being passed over.
        return "@" in path
    return is_library_location(path, pf.function)


def _library_location(raw: RawFrame, pf: ProfileFrame) -> bool:
    """:func:`_known_library`, or a native frame in an operating-system or C/C++
    runtime module (``libc.so.6``, ``libstdc++.so.6``, ``ntdll.dll``) or a system
    or toolchain header (``/usr/include/c++/13/bits/stl_vector.h``). Any other
    module may be the repository's own, built without line tables."""
    from .profile_formats.error_run import NATIVE_PLATFORMS

    if _known_library(pf):
        return True
    if raw.platform not in NATIVE_PLATFORMS:
        return False
    package = raw.package.replace("\\", "/")
    name = package.rsplit("/", 1)[-1]
    system = name == package or bool(_NATIVE_SYSTEM_DIRS_RE.match(package))
    stem = re.sub(r"\.(?:dll|dylib|so(?:\.\d+)*)$", "", name.lower())
    # A versioned name: ``libc-2.31.so``, ``libc++.1.dylib``, ``libobjc.A.dylib``.
    stem = re.sub(r"(?:-\d[\w.]*|\.(?:\d+|a))$", "", stem)
    stem = stem[3:] if stem.startswith("lib") else stem
    file = (raw.abs_path or raw.path).replace("\\", "/")
    return bool(
        (
            name
            and system
            and (stem in _NATIVE_RUNTIME_MODULES or _NATIVE_RUNTIME_MODULE_RE.fullmatch(name))
        )
        or (file and _NATIVE_HEADERS_RE.search(file))
    )


# --- frames to v1 -------------------------------------------------------------


def _outside(raw: RawFrame, pf: ProfileFrame, reason: str) -> dict[str, Any]:
    """A frame the resolver did not join: a library's (looked past) or an
    application frame that stops ``raised_in``. With no in-app flag a frame is
    a library's only at a runtime or installed-package location; any other
    (a container path with no runtime root given, an unindexed class) stops."""
    if reason in _UNMAINTAINED:
        return {"in_app": False, "reason": reason}
    if reason == "outside_root" and raw.in_app is None and _library_location(raw, pf):
        return {"in_app": False, "reason": _LIBRARY}
    return {"in_app": True, "reason": reason}


def _resolved(
    symbol: IndexedSymbol | None, raw: RawFrame, path: str, template: bool
) -> dict[str, Any]:
    if symbol is None:
        # A module body or a template line: no function to name.
        return {"in_app": True, "reason": "template" if template else "module_body"}
    return {
        "path": path,
        "function": symbol.qualified_name,
        "start_line": symbol.start_line,
        "in_app": True,
    }


def _v1_frame(
    raw: RawFrame,
    depth: int,
    placed: ProfileFrame | str | None,
    outcome: dict[str, Any] | None,
) -> dict[str, Any]:
    if placed == _NESTED_PANIC:
        # Stops whatever the frame is: past it lies a panic that is not the one reported.
        body: dict[str, Any] = {"in_app": True, "reason": _NESTED_PANIC}
    elif raw.in_app is False or placed == _LIBRARY:
        body = {"in_app": False, "reason": _LIBRARY}
    elif placed == _PANIC_HANDLER:
        body = {"in_app": False, "reason": _PANIC_HANDLER}
    elif isinstance(placed, str):
        body = {"in_app": True, "reason": placed}
    else:
        body = outcome or {"in_app": True, "reason": "unplaced"}
    frame = {**body, "chain": raw.chain, "depth": depth}
    if raw.line is not None:
        frame["line"] = raw.line
    return frame


@dataclass(frozen=True)
class _Where:
    """Where the code ran (the runtime root) and the checkout its files are read from."""

    runtime: str
    checkout: Path | None


@dataclass
class _Sample:
    """One group's capped frames and what each became."""

    frames: list[tuple[int, RawFrame]]
    #: Per frame: what it became before any join (a reason, or a Go recovery
    #: rule's preset), else the profile frame the resolver reads.
    placed: list[ProfileFrame | str | None]
    outcomes: list[dict[str, Any] | None]


def _resolution_outcomes(
    frames: Sequence[ProfileFrame],
    resolution: FrameResolution,
    raws: Sequence[RawFrame],
    code: CommitCode,
) -> list[dict[str, Any]]:
    by_index = {r.index: r for r in resolution.resolved}
    out: list[dict[str, Any]] = []
    for i, (pf, raw) in enumerate(zip(frames, raws, strict=True)):
        hit = by_index.get(i)
        if hit is not None:
            out.append(_resolved(hit.symbol, raw, hit.path, hit.template_line is not None))
            continue
        reason = resolution.reasons[i] or "unplaced"
        if reason in ("dirty", "edited"):
            reason = code.check.changed_reason
        out.append(_outside(raw, pf, reason))
    return out


# --- the conversion ------------------------------------------------------------


async def convert_errors(
    session: Any,
    repo_id: str,
    run: ErrorRun,
    *,
    runtime_root: str,
    code_for: Callable[[str], CommitCode],
    checkout_root: Path | None = None,
    workload: str | None = None,
    environment: str | None = None,
) -> ErrorConversion:
    """*run* joined to the index as a v1 ``error_event`` document.

    *runtime_root* is where the code ran (the checkout by default); *code_for*
    says, once per distinct sample commit, how that commit's code compares
    with the index (``evidence.add`` builds it from the commit check every run
    gets). *workload* / *environment* pick one series of a file that holds
    several.
    """
    if run.window is None:
        raise EvidenceFormatError(
            f"the {run.format} file records no time, so its window is unknown",
            "export events with their timestamps",
        )
    groups, env, skipped = select_series(run, workload, environment)
    keyed, no_group = group_events(groups, runtime_root)
    grouped, truncated = cap_groups(keyed)
    samples = [_capped_sample(g.sample.frames, runtime_root) for g, _, _ in grouped]
    commits = [sample_commit(g.sample) for g, _, _ in grouped]
    codes = {c: code_for(c) for c in dict.fromkeys(commits) if c is not None}
    loaded: dict[str, Any] = {}
    for commit, code in codes.items():
        batch = [s for s, c in zip(samples, commits, strict=True) if c == commit]
        await _place_at_commit(
            session, repo_id, batch, _Where(runtime_root, checkout_root), code, loaded
        )
    routes = await _stored_routes(session, repo_id, grouped)
    entries = [
        _entry(group, fp, key, sample, commit, routes)
        for (group, fp, key), sample, commit in zip(grouped, samples, commits, strict=True)
    ]
    counts = {**run.skipped, **skipped}
    for name, value in (
        ("events_dropped", run.events_dropped),
        ("no_group", no_group),
        ("groups_truncated", truncated),
        ("frames_dropped", sum(g.sample.frames_dropped for g, _, _ in grouped)),
    ):
        if value:
            counts[name] = value
    document: dict[str, Any] = {
        "format": EVIDENCE_FORMAT,
        "kind": "error_event",
        "window": {"start": run.window[0].isoformat(), "end": run.window[1].isoformat()},
        "tool": {"name": run.tool or _TOOLS.get(run.format, run.format)},
        "errors": entries,
    }
    if counts:
        document["skipped"] = dict(sorted(counts.items()))
    return ErrorConversion(document, env, {"groups": len(entries), "groups_truncated": truncated})


async def _place_at_commit(
    session: Any,
    repo_id: str,
    samples: list[_Sample],
    where: _Where,
    code: CommitCode,
    loaded: dict[str, Any],
) -> None:
    """Every sample at one commit placed through the resolver, in one call."""
    from repowise.core.frame_resolver import frame_paths, load_frame_symbols, resolve_frames

    if code.check.refused is not None:
        for s in samples:
            s.placed = [None] * len(s.frames)
            s.outcomes = [{"in_app": True, "reason": code.check.refused} for _ in s.frames]
        return
    todo = [t for s in samples for t in _to_resolve(s, where.runtime)]
    if not todo:
        return
    frames = await _placed(session, repo_id, [t[2] for t in todo], where, code, loaded)
    symbols, origins = await load_frame_symbols(
        session, repo_id, frame_paths(frames, root=where.runtime), fold_case=sys.platform == "win32"
    )
    resolution = resolve_frames(
        frames,
        root=where.runtime,
        symbols_by_file=symbols,
        dirty_paths=code.check.changed,
        origins=origins,
        read_lines=code.read_lines,
        # An error's frames give the line that ran, not where its function starts.
        executing=True,
    )
    outcomes = _resolution_outcomes(frames, resolution, [t[3] for t in todo], code)
    for (s, i, _, _), outcome in zip(todo, outcomes, strict=True):
        s.outcomes[i] = outcome


def _to_resolve(s: _Sample, runtime_root: str) -> list[tuple[_Sample, int, ProfileFrame, RawFrame]]:
    """*s*'s frames as profile frames, and those the resolver is to place; the
    others (a library, an installed copy) are never resolved."""
    preset = s.placed or [None] * len(s.frames)
    s.placed = [
        reason
        if reason is not None
        else profile_frame(raw, runtime_root)
        if raw.in_app is not False
        else None
        for reason, (_, raw) in zip(preset, s.frames, strict=True)
    ]
    s.outcomes = [None] * len(s.frames)
    todo: list[tuple[_Sample, int, ProfileFrame, RawFrame]] = []
    for i, placed in enumerate(s.placed):
        if placed is None or isinstance(placed, str):
            continue
        todo.append((s, i, placed, s.frames[i][1]))
    return todo


def _scanned_frames(frames: Sequence[RawFrame]) -> list[tuple[int, str]]:
    """Per chain, the first frame found by scanning the stack and every frame
    outward of it: none is joined, and the search for the raising frame stops
    there."""
    out: list[tuple[int, str]] = []
    scanned: set[int] = set()
    for i, raw in enumerate(frames):
        if raw.trust in _SCANNED:
            scanned.add(raw.chain)
        if raw.chain in scanned:
            out.append((i, _STACK_SCAN))
    return out


def _runtime_panic_file(path: str) -> bool:
    """The Go runtime's own ``panic.go``: under a GOROOT's ``src/`` or, built
    with ``-trimpath``, named ``runtime/panic.go`` alone; never an app's file."""
    path = path.replace("\\", "/")
    return path == "runtime/panic.go" or path.endswith("/src/runtime/panic.go")


def _is_go_panic(raw: RawFrame, runtime_root: str) -> bool:
    """The runtime's ``panic`` frame; never a file under the runtime root (the app's own)."""
    from repowise.core.frame_resolver import frame_paths

    if not (_is_go(raw) and raw.function in _GO_PANIC_FUNCTIONS):
        return False
    if not _runtime_panic_file(raw.abs_path or raw.path):
        return False  # a module named runtime is not proof: only the runtime's own file is
    pf = _bare_frame(raw)
    return not (pf.path and frame_paths([pf], root=runtime_root))


def _is_go(raw: RawFrame) -> bool:
    """A Go frame, by its platform or, unsaid (OTel with no SDK language), its file."""
    from .profile_formats.model import frame_language

    return raw.platform == "go" or frame_language(raw.abs_path or raw.path) == "go"


def _recovery_frames(frames: Sequence[RawFrame], runtime_root: str) -> list[tuple[int, str]]:
    """The reported exception's frames above Go's ``panic`` frame, with why they
    are not where it was raised: the recovery that recorded it, or, with two
    panics on the stack, a raising frame that cannot be told."""
    # Any frame named like a panic counts toward "two panics" (fail closed);
    # only the runtime's own one marks where a single panic's recovery ends.
    named = [
        i
        for i, raw in enumerate(frames)
        if raw.chain == 0 and _is_go(raw) and raw.function in _GO_PANIC_FUNCTIONS
    ]
    if len(named) > 1:
        return [(i, _NESTED_PANIC) for i in range(named[-1] + 1) if frames[i].chain == 0]
    panics = [i for i in named if _is_go_panic(frames[i], runtime_root)]
    if not panics:
        return _capture_site(frames, runtime_root)
    # The panic frame itself is passed over too: a -trimpath build names it with
    # no directory, which would otherwise stop the search short of the raiser.
    return [(i, _PANIC_HANDLER) for i in range(panics[0] + 1) if frames[i].chain == 0]


def _capture_site(frames: Sequence[RawFrame], runtime_root: str) -> list[tuple[int, str]]:
    """A Go stack with no panic: its innermost repository frame recorded the
    error, which may have been made deeper, so it names no raising function."""
    for i, raw in enumerate(frames):
        if raw.chain != 0:
            return []
        if _is_go(raw) and _maybe_repo(raw, runtime_root):
            return [(i, _CAPTURE_SITE)]
    return []


def _maybe_repo(raw: RawFrame, runtime_root: str) -> bool:
    """Whether *raw* may be this repository's: marked in-app, or unmarked and
    under the runtime root or at no library location."""
    from repowise.core.frame_resolver import frame_paths

    if raw.in_app is not None:
        return raw.in_app
    pf = _bare_frame(raw)
    return bool(pf.path and frame_paths([pf], root=runtime_root)) or not _known_library(pf)


async def _placed(
    session: Any,
    repo_id: str,
    frames: list[ProfileFrame],
    where: _Where,
    code: CommitCode,
    loaded: dict[str, Any],
) -> list[ProfileFrame]:
    """*frames* with the placements a profile's frames get: relative Python files,
    JVM classes and .NET types onto their files, Go import paths, JavaScript
    through source maps. *loaded* keeps what the index gave across commits."""
    from repowise.core.frame_resolver import (
        anchor_relative_frames,
        load_clr_symbols,
        load_frame_symbols,
        load_jvm_source_paths,
        place_clr_frames,
        place_jvm_frames,
        relative_frame_paths,
    )

    runtime_root = where.runtime
    relative = relative_frame_paths(frames)
    if relative:
        found, _ = await load_frame_symbols(
            session, repo_id, relative, fold_case=sys.platform == "win32"
        )
        frames = anchor_relative_frames(frames, root=runtime_root, indexed=found)
    if any(f.language in ("java", "kotlin") for f in frames):
        if "jvm" not in loaded:
            loaded["jvm"] = await load_jvm_source_paths(session, repo_id)
        frames = list(place_jvm_frames(frames, root=runtime_root, files=loaded["jvm"], by_file_name=True))
    if any(f.language == "go" for f in frames):
        frames = _go_modules(frames, where, code)
    if any(f.language == "csharp" for f in frames):
        if "clr" not in loaded:
            loaded["clr"] = await load_clr_symbols(session, repo_id)
        frames = list(place_clr_frames(frames, root=runtime_root, symbols_by_file=loaded["clr"]))
    if any(f.language in _MAPPED_LANGUAGES for f in frames):
        frames = _mapped(frames, runtime_root, code)
    return frames


def _go_modules(frames: list[ProfileFrame], where: _Where, code: CommitCode) -> list[ProfileFrame]:
    """*frames* with each Go file named by a module path put under the runtime
    root, read from the checkout's go.mod files: only when the checkout is at
    the sample's commit with no go.mod edited, since a moved module would put
    a frame in another directory's file."""
    from .add import _anchor_modules
    from .ingest import uncommitted_paths
    from .profile_formats.model import ProfileRun

    if where.checkout is None or not code.at_head:
        return frames
    edited = uncommitted_paths(where.checkout)
    if edited is None or any(
        p.rsplit("/", 1)[-1] == "go.mod" for p in (*code.check.changed, *edited)
    ):
        return frames
    run = ProfileRun(tuple(frames), (), "samples")
    return list(_anchor_modules(run, where.checkout, where.runtime, "").frames)


def _mapped(frames: list[ProfileFrame], runtime_root: str, code: CommitCode) -> list[ProfileFrame]:
    """*frames* mapped through the checkout's source maps, at the line that ran.
    A map read from disk for another commit than the checkout's may be a later
    build's: its positions are not the release's, so none is used, and a frame
    it would have moved places nowhere (it stops the search)."""
    from .profile_formats.model import ProfileRun
    from .source_maps import remap_profile

    run = ProfileRun(tuple(frames), (), "samples")
    mapped = list(
        remap_profile(
            run,
            root=runtime_root,
            read_lines=code.read_lines,
            dirty_paths=code.check.changed,
            executing=True,
        ).frames
    )
    if code.at_head or not code.from_disk:
        return mapped
    return [f if m == f else replace(f, path="") for f, m in zip(frames, mapped, strict=True)]


#: Stored routes as a Sentry transaction is checked against them: every
#: route's template, and the routes with no parameter as they are stored.
StoredRoutes = tuple[frozenset[str], frozenset[str]]


async def _stored_routes(
    session: Any, repo_id: str, grouped: Sequence[tuple[ErrorGroup, str, str]]
) -> StoredRoutes:
    """The stored routes, read only when a sample has a transaction."""
    if not any(g.sample.transaction for g, _, _ in grouped):
        return frozenset(), frozenset()
    from repowise.core.persistence.crud.http_routes import list_http_routes

    from .route_join import route_template

    paths = [r.path for r in await list_http_routes(session, repo_id)]
    templates = frozenset(route_template(p) for p in paths)
    return templates, frozenset(p for p in paths if "{param}" not in route_template(p))


def transaction_route(
    transaction: str | None, method: str | None, stored: StoredRoutes
) -> tuple[str | None, str | None]:
    """``(method, route)`` a Sentry transaction proves, else ``(None, None)``.

    The REST event omits the transaction's source, so a transaction is a route
    only when it reads as a path template with each dynamic segment a
    parameter (``{id}``, ``:id``, ``<int:id>``) that a stored route has, or,
    with no parameter, is exactly a stored route as it is stored. Anything else
    (a view name, a URL, a static path in another case) is no route, so no
    value a request carried is kept. A ``GET /x`` transaction names its method,
    which must agree with the request's.
    """
    from .format_v1 import is_route_template
    from .route_join import route_template

    if not transaction:
        return None, None
    method, text = _with_method(transaction.strip(), method)
    if method is None or "//" in text or not is_route_template(text):
        return None, None
    templates, exact = stored
    template = route_template(text)
    proved = template in templates if "{param}" in template else text in exact
    return (method, text) if proved else (None, None)


def _with_method(text: str, method: str | None) -> tuple[str | None, str]:
    """*text* without a leading ``GET `` and the method it names, which must
    agree with *method* (None when they disagree)."""
    verb, _, rest = text.partition(" ")
    if verb not in _HTTP_METHODS or not rest.startswith("/"):
        return method, text
    return (verb if method in (None, verb) else None), rest.strip()


def _entry(
    group: ErrorGroup,
    fp: str,
    key: str,
    sample: _Sample,
    commit: str | None,
    routes: StoredRoutes,
) -> dict[str, Any]:
    from .error_groups import RELEASE_UNKNOWN

    if commit is None:
        sample.placed = [None] * len(sample.frames)
        sample.outcomes = [{"in_app": True, "reason": RELEASE_UNKNOWN} for _ in sample.frames]
    s = group.sample
    if s.route is not None:
        method, route = s.method, s.route
    else:
        method, route = transaction_route(s.transaction, s.method, routes)
    entry: dict[str, Any] = {
        "fingerprint": fp,
        "type": group.type,
        "count": group.count,
        "users": group.users,
        "handled": group.handled,
        "level": group.level,
        "status": group.status,
        "first_seen": group.first_seen.isoformat() if group.first_seen else None,
        "last_seen": group.last_seen.isoformat() if group.last_seen else None,
        "seen_scope": group.seen_scope,
        "sample": {
            "event": s.event,
            "commit_sha": commit,
            "method": method,
            "route": route,
            "frames": [
                _v1_frame(raw, depth, placed, outcome)
                for (depth, raw), placed, outcome in zip(
                    sample.frames, sample.placed, sample.outcomes, strict=True
                )
            ],
        },
    }
    entry["group"] = key
    return entry


__all__ = [
    "CommitCode",
    "ErrorConversion",
    "cap_frames",
    "cap_groups",
    "convert_errors",
    "fingerprint_frames",
    "group_events",
    "profile_frame",
    "sample_commit",
    "select_series",
    "transaction_route",
]
