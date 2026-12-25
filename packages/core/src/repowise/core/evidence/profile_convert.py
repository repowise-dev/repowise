"""A profile run joined to the indexed code, written as a ``repowise-evidence-v1`` document.

Every format in :mod:`.profile_formats` comes through here, so frames are
joined one way only: :func:`repowise.core.frame_resolver.resolve_frames`
(the checkout root the caller names, a second signal, folding, a reason per
skipped frame; never a path suffix). The document then goes through the
same ingest as a hand-written one.

Per symbol the run gets both views:

- inclusive (``total``): every stack the symbol is on, once per stack even
  when it recurses. Context only: a function that only calls things has a
  large inclusive share and costs nothing itself.
- self, the cost a run is ranked by: stacks whose innermost maintained repo
  frame is the symbol (or a module body an import it started runs, below). Frames below it that nobody here maintains (built-ins,
  the standard library, dependencies, vendored or generated files) are
  charged to it, so time spent in I/O, a C extension or a library stays with
  the code that called it. A wait is not: a stack blocked in an event loop's
  select, a thread or process join, a queue get, a future's result or a sleep
  (:data:`WAIT_FRAMES`) charges no self time, since the time went to whatever
  ran elsewhere, not to the caller. A stack whose innermost repo frame was
  skipped charges no self time at all.

The run's time is split four ways, each stack into exactly one:

- ``waits``: blocked in a wait frame below its innermost maintained repo frame
  (or anywhere, with no repo frame, unless the thread is idle: below);
- ``libraries``: not waiting, and a library frame (:func:`is_library_frame`:
  a dependency or the standard library, GOROOT, CPython's ``Lib``, the JDK and
  Node's ``node:`` modules included) runs below its innermost repo frame, or
  anywhere on a stack with no repo frame;
- ``repo_self``: neither, and the innermost repo frame is a production
  function or template line (``code_origin``): time in production repo code itself, the
  built-ins and runtime it called included. An import a production function's
  call started (:meth:`_Tally._import_owner`) counts here too, libraries it
  loads included, not waits: it is that function's self time on its row, and
  the step (moving the import) is in repo code;
- the rest: test or tooling code, module bodies no function's import
  owns (the libraries they and their class bodies import included, a
  library's lazy ``__getattr__`` import too: that time loads them, it does
  not call them), unresolved frames, and stacks with no repo frame that run
  only the runtime.

A Python stack with no repo frame whose innermost frame parks a thread waiting for
work (:func:`is_idle_leaf`: a wait frame, or a frame a sampler shows above
such a C call, :data:`IDLE_LEAVES`) and that waits on no other process is
``idle``: a prefork server's master, a pool's idle workers waiting on their
queue. An event loop's select stays a wait: a coroutine may be awaiting its
query there, with no repo frame on the stack. No request waited on it, so it is not a wait; it is counted
apart (``idle_share`` in :meth:`ProfileConversion.summary`) with the rest.
So is a Python thread's own loop parked the same way (:meth:`_Tally._parked_loop`):
a stack whose one maintained repo frame is the function a thread or greenlet
start runs (:data:`THREAD_STARTS`), waiting below it as above, or the stack's
leaf on a line that calls ``time.sleep`` (:func:`_sleeping_frames`). A poll loop such as ``queue.get(timeout=1)``
then ``time.sleep(1)`` costs nothing; any work it runs has a frame below it and
counts as before. The stack adds to no row, its function's included.

Import time is a row of its own. A Python module body (``<module>``: a
file's top level, run when it is imported) is the row ``<path>::<module>``
(:data:`MODULE_FUNCTION`, no line), ranked by self time with the functions,
like a function: its self time is every stack whose innermost maintained repo
frame is that module body (its own top-level code, the libraries and
standard-library modules it imports, and the import machinery finding them),
and its inclusive time is the whole import, the repo modules it imports in
turn included. Each of those repo modules is a row of its own, so a module
that only imports others ranks by what it costs itself, never by the
cumulative import: deferring it saves only the modules nothing else in the
run needs, which a profile cannot tell. A module a function imports is
driven by that function, and a library a function imports stays the
function's (kind ``import``). An import a production function's call
started is that function's self time too, through every repo module the
import runs (:meth:`_Tally._import_owner`): the stack shows the function, then
nothing but import machinery and repo module bodies down to the time, so a
lazy loader that pulls in half the program (``poetry``'s ``_load_plugins``)
ranks with what it cost, its ``inside`` naming the repo module it imports by
path (kind ``import``). The module bodies keep their inclusive time. When
anything else sits on that path (a library's plugin loader, a test function, a
module's top level with no function above it) the profile does not show
which function asked for the import, and the module rows keep the time as
before. The row's ``inside`` names what the import spent
its time on, by top-level package for a library or the standard library (kind
``library``: ``sqlalchemy``, ``json``), by path for a repo module it imports
(kind ``import``), by name for a repo function run at import time (kind
``repo``), ``own`` for the module's own top-level code and ``import`` for the
machinery itself. An installed library's item
(``site-packages``) of a module that was imported (not the program's entry
script) carries ``"called": false`` when no
stack of the run entered that package from code (:meth:`_Tally._mark_calls`):
the run paid to load it and never ran it. Ceiling: a call too short to take
a sample reads as never called. Ceiling: a Go package initializer or a
JavaScript module wrapper has no row (no probe profile shows them above the
share rule); its self time counts under ``self_unattributed`` as
``module_body``.

A Jinja template's frame (``frame_resolver.jinja_template_line``) is a row per
template line, ``<path>::<template>:<line>``, ranked by self time like a
function: a template line that lazy-loads a relationship holds that load's
time. Its ``drivers`` skip the templates around it (a base layout, an
include) to the code that rendered it; a repo function a template line calls
is driven by that line (``<path>:<line>``). Two or more lines of one template
driving the same function are one driver, ``<path>:<line>,<line>`` at the
template's summed share, so a template that calls it from several lines is
not cut from the list by a lighter function.

``explained`` (weight on stacks with a production frame anywhere) is still
written for older readers; it says nothing about cost, since a CLI's entry
function is on every stack.

Per symbol the run also gets what its time went to and what drove it, each as
a share of its inclusive weight, up to :data:`TOP_SPLIT` of each:

- ``inside``: the frame directly below the symbol's innermost occurrence on
  each stack, by ``name`` and ``kind`` (``format_v1.INSIDE_KINDS``): ``own`` when
  the symbol is the leaf, ``repo`` for a maintained repo frame, else by the
  unmaintained frames down to the next repo frame: ``wait`` when one blocks
  (:func:`is_wait_frame`, so a subprocess or an event loop the symbol waits on
  is a wait), ``import`` when one is import machinery, ``library`` when the
  frame is one (:func:`is_library_frame`, the rule the run's split uses),
  ``native`` otherwise (a built-in, the Go runtime, assembly). A callee seen
  with several kinds keeps the one with the most weight. This is
  ``go tool pprof -peek``'s callee list with the flat time as ``own``. A callee
  also names its heaviest ``leaf``, the frame its stacks end in (``name``,
  ``kind`` as above, ``share``), when that is not the callee itself: what a
  library call spends its time on. A stack that runs a deep copy below the
  callee (``next_step.LIBRARY_COPIES``: ``deepClone``, ``cloneDeep``,
  ``copy.deepcopy``) ends, for this, in the outermost such copy, since its last
  frame is only the copy's own recursion (arktype's ``_clone``).
- ``drivers``: the nearest maintained repo frame above the symbol's outermost
  occurrence (the code that drove it, through any library in between), else
  the frame directly above; a root frame has none. A Python def nested in an
  indexed function that the index holds no symbol for (``nested_def``, a
  coroutine ``_do`` run by ``run_async(_do())``) drives as that function when
  the function is above it on the stack (:meth:`_Tally._driver_key`).
"""

from __future__ import annotations

import re
import sys
from bisect import bisect_right
from collections import Counter, defaultdict
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from repowise.core.code_origin import is_vendored_or_generated_path, path_origin
from repowise.core.frame_resolver import (
    frame_paths,
    js_starts_function,
    js_tail,
    parse_clr_frame,
    parse_jvm_frame,
    resolve_frames,
)

from .format_v1 import (
    _LONG_TEXT,
    EVIDENCE_FORMAT,
    MAX_SPLIT_ITEMS,
    MODULE_FUNCTION,
    TEMPLATE_FUNCTION,
    EvidenceFormatError,
    template_row_id,
)
from .next_step import CALLED_KINDS, LIBRARY_COPIES

if TYPE_CHECKING:
    from repowise.core.frame_resolver import (
        FrameResolution,
        ProfileFrame,
        SkipReason,
        WorkingTreeFile,
    )
    from repowise.core.jinja_setup import JinjaSetup
    from repowise.core.workspace.repo_index import IndexedSymbol

    from .profile_formats import ProfileRun, Stack
    from .profile_formats.model import StackTally

#: The v1 reason for a frame outside the checkout, which the store counts apart.
_OUTSIDE = "outside_repo"
#: Frame outcomes that are code nobody here maintains: charged to the repo caller.
_UNMAINTAINED = frozenset({"outside_root", "vendored", "generated", "compiler_made"})

#: Frames that block rather than work, by the standard-library file that
#: defines them (path suffix) and the function's last name segment. Only frames
#: below a stack's innermost maintained repo frame are checked, so a repo file
#: with the same name is never one. An event loop's turn counts too: below the
#: repo frame that started the loop, it is the loop's own bookkeeping and
#: library callbacks, not that caller's work (a repo coroutine the loop runs is
#: a repo frame of its own, so its stacks never reach this check).
WAIT_FRAMES: dict[str, frozenset[str]] = {
    "selectors.py": frozenset({"select"}),
    "asyncio/base_events.py": frozenset({"run_forever", "_run_once"}),
    "threading.py": frozenset({"wait", "wait_for", "join", "_wait_for_tstate_lock", "acquire"}),
    "queue.py": frozenset({"get", "put", "join"}),
    "concurrent/futures/_base.py": frozenset({"result", "exception", "wait", "as_completed"}),
    "multiprocessing/connection.py": frozenset(
        {"wait", "poll", "_poll", "recv", "recv_bytes", "_recv", "_recv_bytes"}
    ),
    "multiprocessing/pool.py": frozenset({"get", "wait", "join"}),
    "multiprocessing/queues.py": frozenset({"get"}),
    "multiprocessing/process.py": frozenset({"join"}),
    "multiprocessing/popen_fork.py": frozenset({"wait", "poll"}),
    "subprocess.py": frozenset({"wait", "_wait", "_try_wait", "communicate", "_communicate"}),
}
#: Runtime frames with no source file that block, by the name profilers give
#: them: Python built-ins (pyinstrument, py-spy), Go's scheduler, V8's idle.
WAIT_FUNCTIONS = frozenset(
    {
        "time.sleep", "select.select", "poll.poll", "epoll.poll", "devpoll.poll",
        "kqueue.control", "lock.acquire", "RLock.acquire", "os.waitpid", "os.wait",
        "os.wait3", "os.wait4", "_winapi.WaitForSingleObject",
        "_winapi.WaitForMultipleObjects", "runtime.gopark", "runtime.goparkunlock",
        "runtime.notetsleepg", "time.Sleep", "(idle)", "Atomics.wait",
    }
)  # fmt: skip

#: Frames a sampler without native frames (py-spy's default) shows as the leaf
#: of a thread parked waiting for work, by path suffix and last name segment:
#: the blocking call below them is C (a ``SimpleQueue.get``, a ``select``, the
#: event hub's loop). Read only as a stack's leaf with no repo frame on it
#: (:meth:`_Tally._charge`): a pool worker running work has more below it.
IDLE_LEAVES: dict[str, frozenset[str]] = {
    "concurrent/futures/thread.py": frozenset({"_worker"}),
    "gunicorn/arbiter.py": frozenset({"sleep", "wait_for_signals"}),
    "gevent/_threading.py": frozenset({"acquire_with_timeout"}),
}
#: Frames that start a thread or a greenlet and call its function, by path
#: suffix and last name segment: ``Thread.run`` calls a target, and
#: ``_bootstrap_inner`` a subclass's own ``run``.
THREAD_STARTS: dict[str, frozenset[str]] = {
    "threading.py": frozenset({"run", "_bootstrap_inner"}),
    "gevent/greenlet.py": frozenset({"run"}),
}
#: Wait frames that can be a request blocked on its own I/O with no repo frame
#: on the stack: an event loop's select or turn (asyncio, a ``select`` or
#: ``poll`` built-in) while a coroutine awaits a query. Never idle.
_LOOP_WAITS = frozenset({"select", "run_forever", "_run_once", "poll", "control"})
#: Waits for a result another thread is computing (a future's result, a
#: thread's join): a caller awaiting work in flight, never a thread parked for
#: work, wherever they sit on the stack. ``Thread.start`` waits until the new
#: thread runs, which under the GIL lasts until that thread lets go of it: an
#: executor that starts a thread per task (a pool per call) holds its caller
#: there while the task runs.
_THREAD_RESULT_WAITS: dict[str, frozenset[str]] = {
    "concurrent/futures/_base.py": frozenset({"result", "exception", "wait", "as_completed"}),
    "threading.py": frozenset({"join", "_wait_for_tstate_lock", "start"}),
}
#: The same, and a process pool's ``get``, ``wait`` and ``join``.
_RESULT_WAITS: dict[str, frozenset[str]] = {
    **_THREAD_RESULT_WAITS,
    "multiprocessing/pool.py": frozenset({"get", "wait", "join"}),
}
#: Libraries that run work in other processes and wait on them by path
#: fragment: pytest-xdist's controller and its execnet channels wait on test
#: workers, never for work of their own.
_PROCESS_WAIT_PATHS = ("/xdist/", "/execnet/")
#: Frames that start or wait on Python worker processes, which py-spy
#: ``--subprocesses`` samples (a ``subprocess`` may run any program, which it does not).
_PYTHON_WORKER_PATHS = ("/multiprocessing/", "/concurrent/futures/process.py", *_PROCESS_WAIT_PATHS)

#: .NET frames that block, by type (``Namespace.Type+Nested``, as
#: :attr:`~repowise.core.frame_resolver.ClrFrameName.type_name` spells it) and
#: method: a monitor, a wait handle, a semaphore or event, a sleep, a join, a
#: blocking wait on a task, and the socket engine's poll. ``dotnet-trace``
#: samples every managed thread, a blocked one too, as the method it blocks in.
CLR_WAITS: dict[str, frozenset[str]] = {
    "System.Threading.Monitor": frozenset({"Wait", "ObjWait", "Enter", "ReliableEnter"}),
    "System.Threading.WaitHandle": frozenset(
        {"WaitOne", "WaitOneNoCheck", "WaitOneCore", "WaitAny", "WaitAll", "WaitMultiple",
         "WaitMultipleIgnoringSyncContext"}
    ),
    "System.Threading.Thread": frozenset({"Sleep", "SleepInternal", "Join"}),
    "System.Threading.LowLevelLifoSemaphore": frozenset({"Wait", "WaitForSignal", "WaitCore", "WaitNative"}),
    "System.Threading.LowLevelMonitor": frozenset({"Wait", "WaitCore"}),
    "System.Threading.LowLevelLock": frozenset({"WaitAndAcquire"}),
    "System.Threading.SemaphoreSlim": frozenset({"Wait", "WaitUntilCountOrTimeout"}),
    "System.Threading.ManualResetEventSlim": frozenset({"Wait"}),
    "System.Threading.WaitSubsystem": frozenset({"Wait", "Sleep"}),
    "System.Threading.Tasks.Task": frozenset(
        {"Wait", "InternalWait", "InternalWaitCore", "SpinThenBlockingWait", "WaitAll", "WaitAny"}
    ),
    "System.Runtime.CompilerServices.TaskAwaiter": frozenset({"GetResult"}),
    "Interop+Sys": frozenset({"WaitForSocketEvents"}),
    "Interop+Kernel32": frozenset(
        {"WaitForSingleObject", "WaitForMultipleObjects", "WaitForMultipleObjectsEx", "SleepEx"}
    ),
}  # fmt: skip
#: .NET waits for a result another thread computes (a task's, a thread's
#: end): a caller awaiting work in flight, never a thread parked for work.
_CLR_RESULT_WAITS: dict[str, frozenset[str]] = {
    "System.Threading.Thread": frozenset({"Join"}),
    "System.Threading.Tasks.Task": CLR_WAITS["System.Threading.Tasks.Task"],
    "System.Runtime.CompilerServices.TaskAwaiter": frozenset({"GetResult"}),
}
#: .NET runtime threads that wait for events in a loop of their own, by the
#: frame they wait in: the socket engine's epoll loop, a file watcher's inotify
#: read and the finalizer thread between finalizations. Idle when nothing
#: managed runs below that frame (:meth:`_Tally._is_idle`).
_CLR_PARKS: dict[str, frozenset[str]] = {
    "System.Net.Sockets.SocketAsyncEngine": frozenset({"EventLoop"}),
    "System.IO.FileSystemWatcher+RunningInstance": frozenset({"TryReadEvent"}),
    "System.GC": frozenset({"RunFinalizers"}),
}
#: .NET lock contention: a thread waiting for a lock another thread holds,
#: which a request can be doing with no repo frame on its stack. Never idle.
_CLR_CONTENTION: dict[str, frozenset[str]] = {
    "System.Threading.Monitor": frozenset({"Enter", "ReliableEnter", "TryEnter"}),
    "System.Threading.Lock": frozenset({"Enter", "TryEnterSlow", "EnterAndGetCurrentThreadId"}),
}
#: The leaves ``dotnet-trace``'s thread-time export puts under every stack: the
#: thread ran managed code (``CPU_TIME``) or was in native code, blocked or not
#: (``UNMANAGED_CODE_TIME``).
CLR_CPU_LEAF = "CPU_TIME"
_CLR_TIME_LEAVES = frozenset({CLR_CPU_LEAF, "UNMANAGED_CODE_TIME"})


def _clr_member(frame: ProfileFrame) -> tuple[str, str] | None:
    """``(type_name, method)`` of a .NET frame, else None."""
    if frame.language != "csharp":
        return None
    name = parse_clr_frame(frame.function)
    return (name.type_name, name.method) if name is not None else None


def _clr_in(frame: ProfileFrame, table: Mapping[str, frozenset[str]]) -> bool:
    member = _clr_member(frame)
    return member is not None and member[1] in table.get(member[0], ())


def is_clr_time_leaf(frame: ProfileFrame) -> bool:
    """Whether *frame* is a ``dotnet-trace`` thread-time leaf (:data:`_CLR_TIME_LEAVES`)."""
    return not frame.path and frame.function in _CLR_TIME_LEAVES


def _clr_parks(frame: ProfileFrame) -> bool:
    """Whether *frame* is a .NET wait (:data:`CLR_WAITS`) or a runtime thread's
    wait for events (:data:`_CLR_PARKS`)."""
    return _clr_in(frame, CLR_WAITS) or _clr_in(frame, _CLR_PARKS)


def _clr_managed_work(frame: ProfileFrame) -> bool:
    """Whether *frame* runs managed code of its own: a .NET method other than a
    P/Invoke stub (``Interop+Sys.Read``), which only enters native code."""
    member = _clr_member(frame)
    return member is not None and not member[0].startswith("Interop+")


def clr_module(frame: ProfileFrame) -> str | None:
    """The assembly a .NET frame names (``Calc`` of ``Calc!Shop.Cart.Total()``), else None."""
    if frame.language != "csharp" or "!" not in frame.function:
        return None
    return frame.function.split("!", 1)[0]


#: Frames that start or wait on another process, whose own work a profile of
#: this process does not hold: by the standard-library path (a fragment of it)
#: and by the name a runtime frame with no source file carries. Python's
#: multiprocessing, process pools and subprocess; Go's os/exec; Node's
#: child_process, cluster and worker threads (``--cpu-prof`` writes each
#: process and worker thread to a file of its own). ``multiprocessing.dummy``
#: runs threads, so it is left out.
CHILD_PROCESS_PATHS = (
    "/multiprocessing/", "/concurrent/futures/process.py", "/subprocess.py",
    "node:child_process", "node:internal/child_process", "node:cluster",
    "node:internal/cluster/", "node:worker_threads",
)  # fmt: skip
#: Node modules, matched whole, that create a worker thread or pass messages to
#: one: ``Worker`` and its message ports. Other modules under
#: ``node:internal/worker/`` run in the calling thread (``structuredClone`` is
#: defined in ``js_transferable``), so a prefix match would misread them.
NODE_WORKER_MODULES = frozenset({"node:internal/worker", "node:internal/worker/io"})
#: Node's synchronous child-process calls, matched by module and name: the
#: calling thread blocks in them until the child exits, so a sample there is
#: that thread waiting on the child (:func:`is_node_sync_spawn`).
NODE_SYNC_SPAWNS = frozenset({"spawnSync", "execSync", "execFileSync"})
_NODE_CHILD_PROCESS_MODULES = frozenset({"node:child_process", "node:internal/child_process"})
CHILD_PROCESS_FUNCTIONS = frozenset(
    {
        "posix.fork", "os.fork", "posix.posix_spawn", "os.posix_spawn", "os.waitpid",
        "_winapi.CreateProcess", "os.StartProcess", "syscall.forkExec", "syscall.StartProcess",
    }
)  # fmt: skip
#: Go function-name prefixes: ``os/exec`` and the process handle it waits on.
_CHILD_PROCESS_PREFIXES = ("os/exec.", "os.(*Process).")

#: Entries of ``inside`` and of ``drivers`` kept per symbol, costliest first.
TOP_SPLIT = MAX_SPLIT_ITEMS
#: Where a Python package's top-level name starts in a library path: after an
#: installer's directory, else after the standard library's.
_INSTALLED_RE = re.compile(r"(?:^|/)(?:site|dist)-packages/(?P<top>[^/]+)")
_STDLIB_RE = re.compile(r"(?:^|/)(?:Lib|lib(?:64)?/python\d+(?:\.\d+)?)/(?P<top>[^/]+)")
#: Where an npm package's name starts: after a ``node_modules/``, scoped or not. The
#: last one names the package (pnpm's ``.pnpm/<name>@<version>/node_modules/<name>``,
#: a dependency's own nested ``node_modules``); ``.pnpm`` and ``.bin`` are no package.
_NODE_MODULES_RE = re.compile(r"(?<![^/])node_modules/(?P<top>@[^/]+/[^/]+|[^/.@][^/]*)(?=/)")
#: Import machinery, by path fragment: CPython's frozen importlib, Node's module loader.
_IMPORT_PATHS = ("importlib._bootstrap", "node:internal/modules/")
_IMPORT_FUNCTIONS = frozenset({"__import__", "importlib.import_module", "import_module"})


def is_import_frame(frame: ProfileFrame) -> bool:
    """Whether *frame* is import machinery (:data:`_IMPORT_PATHS`)."""
    path = frame.path.replace("\\", "/")
    return frame.function in _IMPORT_FUNCTIONS or any(p in path for p in _IMPORT_PATHS)


def package_name(path: str) -> str:
    """The top-level package a library module file belongs to, as ``import`` names it.

    ``.../site-packages/sqlalchemy/orm/__init__.py`` -> ``sqlalchemy``,
    ``.../Lib/json/decoder.py`` -> ``json``, ``.../lib/python3.12/typing.py`` ->
    ``typing``, ``<frozen posixpath>`` -> ``posixpath``. A path under neither
    gives its file's module name.
    """
    norm = path.replace("\\", "/").rstrip("/")
    if norm.startswith("<frozen "):  # a frozen standard-library module
        return norm.removeprefix("<frozen ").rstrip(">").split(".")[0]
    match = _INSTALLED_RE.search(norm) or _STDLIB_RE.search(norm)
    if match:
        top = match.group("top")
    else:
        parts = norm.rsplit("/", 2)
        top = parts[-2] if parts[-1] == "__init__.py" and len(parts) > 1 else parts[-1]
    return top.removesuffix(".py") or top


def library_package(frame: ProfileFrame) -> str | None:
    """The installed package a library frame runs in, as its package manager names
    it; ``None`` for the standard library, the runtime, or a frame naming none.

    npm's from the last ``node_modules/`` in the path (``prettier``,
    ``@ark/util``, pnpm's store included), Python's from ``site-packages``
    (:func:`package_name`), and a JVM frame's Java package outside the JDK
    (``com.fasterxml.jackson.databind``: a JVM profile names classes, not jars),
    the Kotlin and Scala standard libraries left out as well. Read only for frames
    the split calls library code: a pathless JVM frame may be this checkout's own
    class left unplaced, so it names none.
    """
    path = frame.path.replace("\\", "/")
    npm = [m["top"] for m in _NODE_MODULES_RE.finditer(path)]
    if npm:
        return npm[-1]
    if _INSTALLED_RE.search(path):
        return package_name(path)
    if frame.language in ("java", "kotlin") and not frame.function.startswith(_JDK_NAMES):
        jvm = parse_jvm_frame(frame.function)
        if jvm is not None and jvm.package and jvm.package[0] not in ("kotlin", "scala"):
            return ".".join(jvm.package)
    return None


def installed_module_path(path: str) -> str | None:
    """Where an installed Python module file sits inside its installer's
    directory (``.../site-packages/pkg/mod.py`` -> ``pkg/mod.py``); None for a
    path in no ``site-packages`` or ``dist-packages``."""
    norm = path.replace("\\", "/")
    match = _INSTALLED_RE.search(norm)
    return norm[match.start("top") :] if match else None


def _written_name(name: str) -> str:
    """*name* as the v1 parser reads it: no control characters, at most :data:`_LONG_TEXT`."""
    return "".join(c if ord(c) >= 0x20 else " " for c in name).strip()[:_LONG_TEXT] or "(unknown)"


def is_native_frame(frame: ProfileFrame) -> bool:
    """Whether *frame* runs code with no source: a built-in or the language runtime.

    A frame with no file (V8's natives, a collapsed stack's bare name), one
    pyinstrument files under ``<built-in>`` or cProfile under ``~``, assembly
    (Go's ``memeqbody``), and Go's ``runtime`` package.
    """
    path = frame.path
    if not path:
        # A bare name: the runtime's when it is a V8 marker (``(program)``), Go's
        # ``runtime`` or an unqualified native (``writev``); a qualified name a
        # collapsed stack gives a library frame (``java/util/HashMap.get``,
        # ``std::sort``, ``gorm.(*DB).First``) is a library.
        name = frame.function
        if name.startswith(("(", "runtime.")):
            return True
        return not any(mark in name for mark in (".", "/", "::"))
    if path == "~" or path.startswith("<built-in") or path.lower().endswith((".s", ".asm")):
        return True
    return frame.language == "go" and frame.function.startswith("runtime.")


#: The JDK's packages, as a collapsed stack with no files names them (dots or slashes).
_JDK_NAMES = (
    "java.", "java/", "javax.", "javax/", "jdk.", "jdk/", "sun.", "sun/", "com.sun.", "com/sun/",
)  # fmt: skip


def is_library_frame(frame: ProfileFrame, reason: str | None) -> bool:
    """Whether *frame*, joined with skip *reason*, runs library code: code nobody
    here maintains that has a source, so a dependency or the standard library.

    A vendored or generated file is always one. Outside the checkout a frame with
    a file is one unless it is the runtime or a built-in (:func:`is_native_frame`)
    or import machinery (:func:`is_import_frame`, import time: the module it
    loads decides): a module cache or ``site-packages``, GOROOT, CPython's
    ``Lib`` and frozen modules, Node's ``node:`` modules. A frame with no file
    (a collapsed stack's bare name, or a placeholder such as ``<string>`` for
    code built at run time) says only its name, which places it only when it is
    the JDK's (:data:`_JDK_NAMES`, ``java/util/HashMap.get``); an application's
    own pathless frames are not known to be library code.
    """
    if reason in ("vendored", "generated", "compiler_made"):
        return True
    if reason != "outside_root" or is_native_frame(frame) or is_import_frame(frame):
        return False
    path = frame.path
    has_file = bool(path) and (not path.startswith("<") or path.startswith("<frozen "))
    return has_file or frame.function.startswith(_JDK_NAMES)


def is_child_process_frame(frame: ProfileFrame) -> bool:
    """Whether *frame* starts or waits on another process (:data:`CHILD_PROCESS_PATHS`)."""
    if frame.function in CHILD_PROCESS_FUNCTIONS or frame.function.startswith(
        _CHILD_PROCESS_PREFIXES
    ):
        return True
    if frame.path in NODE_WORKER_MODULES:
        return True
    path = _rooted(frame.path)
    if "/multiprocessing/dummy/" in path or is_vendored_or_generated_path(path):
        return False
    return any(part in path for part in CHILD_PROCESS_PATHS)


def is_node_sync_spawn(frame: ProfileFrame) -> bool:
    """Whether *frame* is Node blocked on a child process it started synchronously
    (:data:`NODE_SYNC_SPAWNS`)."""
    return (
        frame.path in _NODE_CHILD_PROCESS_MODULES
        and frame.function.rsplit(".", 1)[-1] in NODE_SYNC_SPAWNS
    )


def _rooted(raw: str) -> str:
    """*raw* with ``/`` separators and a leading ``/``, so the standard library's
    short paths (py-spy without ``--full-filenames``: ``multiprocessing/pool.py``)
    match the suffixes their full paths match."""
    path = raw.replace("\\", "/")
    return path if path.startswith("/") else "/" + path


def _merged_profile_timing(runs: Sequence[ProfileRun]) -> tuple[int | None, float | None]:
    """Count all profiles, but only report a maximum when all spans are known."""
    counts = [run.profile_count for run in runs if run.profile_count is not None]
    spans = [run.longest_profile_span for run in runs if run.longest_profile_span is not None]
    return (
        sum(counts) if len(counts) == len(runs) else None,
        max(spans, default=None) if len(spans) == len(runs) else None,
    )


def merge_runs(runs: Sequence[ProfileRun]) -> ProfileRun:
    """Several profiles of one run (a parent and its workers) as one run.

    Frames the files share become one frame and equal stacks add up, so the
    merged run reads like one file that sampled every process. The runs must
    count in one unit and come from one tool: samples of different units or
    samplers do not add up (:class:`EvidenceFormatError` otherwise). The
    clock is checked by the caller, which knows the one the user named.

    Runs that keep a :attr:`~.profile_formats.model.ProfileRun.timeline` (V8
    profiles of one machine's processes and worker threads, on one clock)
    mark each sample taken while another of the runs was busy
    (:func:`_busy_spans`) as :attr:`~.profile_formats.model.Stack.handed`:
    a thread that waits then may be waiting on that work, which the merged
    run holds on the other run's own stacks (:meth:`_Tally._charge`).
    """
    from .profile_formats.model import ProfileRun, StackTally

    if len(runs) == 1:
        return runs[0]
    units = sorted({run.unit for run in runs})
    if len(units) > 1:
        raise EvidenceFormatError(
            f"the profiles count in different units ({', '.join(units)}), so their "
            "weights do not add up",
            "profile every process with the same profiler and options, then add them together",
        )
    tools = sorted({run.tool_name for run in runs if run.tool_name})
    if len(tools) > 1:
        raise EvidenceFormatError(
            f"the profiles come from different tools ({', '.join(tools)}), whose samples "
            "do not add up",
            "profile every process with the same profiler, then add them together",
        )
    index: dict[ProfileFrame, int] = {}
    tally = StackTally()
    skipped: Counter[str] = Counter()
    busy = [_busy_spans(run) for run in runs]
    for n, run in enumerate(runs):
        local = [index.setdefault(frame, len(index)) for frame in run.frames]
        _add_run(tally, run, local, [*busy[:n], *busy[n + 1 :]])
        skipped.update(run.skipped)
    failed = [run.tests_failed for run in runs if run.tests_failed is not None]
    profile_count, longest_profile_span = _merged_profile_timing(runs)
    return ProfileRun(
        frames=tuple(index),
        stacks=tally.stacks(),
        unit=units[0],
        value_kind=next((run.value_kind for run in runs if run.value_kind), None),
        tool_name=tools[0] if tools else None,
        tool_version=next((run.tool_version for run in runs if run.tool_version), None),
        skipped=dict(skipped),
        tests_failed=sum(failed) if failed else None,
        # A command only when every profile names the same one.
        command=runs[0].command if len({run.command for run in runs}) == 1 else None,
        processes=sum(run.processes or 1 for run in runs),
        profile_count=profile_count,
        longest_profile_span=longest_profile_span,
    )


def _busy_spans(run: ProfileRun) -> list[tuple[float, float]]:
    """When *run* did work of its own, from its timeline: each sample's span
    whose stack neither waits (:func:`is_wait_frame`, V8's ``(idle)``) nor
    blocks on a child process (:func:`is_node_sync_spawn`)."""
    waiting = [is_wait_frame(f) or is_node_sync_spawn(f) for f in run.frames]
    return [
        (at, at + weight)
        for frames, at, weight in run.timeline
        if weight > 0 and frames and not any(waiting[i] for i in frames)
    ]


def _add_run(
    tally: StackTally,
    run: ProfileRun,
    local: Sequence[int],
    others: Sequence[Sequence[tuple[float, float]]],
) -> None:
    """*run*'s stacks into *tally* under the *local* frame indices. A run with a
    timeline adds each sample, marked handed when it starts while one of the
    *others* runs was busy (:func:`_busy_spans`)."""
    if not run.timeline:
        for stack in run.stacks:
            tally.add(
                tuple(local[i] for i in stack.frames), stack.weight, stack.samples,
                handed=stack.handed,
            )
        return
    busy = _merged_spans(span for spans in others for span in spans)
    starts = [start for start, _ in busy]
    for frames, at, weight in run.timeline:
        k = bisect_right(starts, at) - 1
        handed = k >= 0 and at < busy[k][1]
        tally.add(tuple(local[i] for i in frames), weight, handed=handed)


def _merged_spans(spans: Iterable[tuple[float, float]]) -> list[tuple[float, float]]:
    """*spans* sorted, with the ones that touch or overlap joined into one."""
    out: list[tuple[float, float]] = []
    for start, end in sorted(spans):
        if out and start <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], end))
        else:
            out.append((start, end))
    return out


def _with_clr_libraries(
    frames: Sequence[ProfileFrame], reasons: Sequence[str | None], library: list[bool]
) -> list[bool]:
    """*library* with every .NET frame of an assembly none of the checkout's
    code is in marked as a library: ``dotnet-trace`` writes no file, so the
    assembly is what says a framework or package frame (``System.Private.CoreLib``,
    ``Microsoft.EntityFrameworkCore``) from one of the repo's own types that
    did not join (a closure the index has no type for)."""
    own = {clr_module(f) for f, r in zip(frames, reasons, strict=True) if r != "outside_root"} - {
        None
    }
    return [
        lib or (r == "outside_root" and clr_module(f) is not None and clr_module(f) not in own)
        for f, r, lib in zip(frames, reasons, library, strict=True)
    ]


def is_wait_frame(frame: ProfileFrame) -> bool:
    """Whether *frame* blocks (:data:`WAIT_FRAMES`, :data:`WAIT_FUNCTIONS`, :data:`CLR_WAITS`)."""
    if frame.function in WAIT_FUNCTIONS or _clr_in(frame, CLR_WAITS):
        return True
    path = _rooted(frame.path)
    name = frame.function.rsplit(".", 1)[-1]
    return any(
        name in names and (path.endswith("/" + suffix))
        for suffix, names in WAIT_FRAMES.items()
    ) and not is_vendored_or_generated_path(path)


def awaits_result(frame: ProfileFrame) -> bool:
    """Whether *frame* waits for a result in flight elsewhere (:data:`_RESULT_WAITS`,
    :data:`_PROCESS_WAIT_PATHS`, :data:`_CLR_RESULT_WAITS`)."""
    path = _rooted(frame.path)
    if any(part in path for part in _PROCESS_WAIT_PATHS) or _clr_in(frame, _CLR_RESULT_WAITS):
        return True
    name = frame.function.rsplit(".", 1)[-1]
    return any(name in names and path.endswith("/" + s) for s, names in _RESULT_WAITS.items())


def _named_in(frame: ProfileFrame, table: Mapping[str, frozenset[str]]) -> bool:
    """Whether *frame*'s path ends in a key of *table* whose names hold its last name segment."""
    path = _rooted(frame.path)
    name = frame.function.rsplit(".", 1)[-1]
    return any(name in names and path.endswith("/" + suffix) for suffix, names in table.items())


def is_idle_leaf(frame: ProfileFrame) -> bool:
    """Whether *frame*, as a stack's innermost frame, is a thread parked waiting
    for work: a wait frame (:func:`is_wait_frame`) other than an event loop's
    (:data:`_LOOP_WAITS`), or one of :data:`IDLE_LEAVES`."""
    name = frame.function.rsplit(".", 1)[-1]
    if is_wait_frame(frame):
        return name not in _LOOP_WAITS
    path = _rooted(frame.path)
    return any(
        name in names and path.endswith("/" + suffix) for suffix, names in IDLE_LEAVES.items()
    )


#: A line that calls ``time.sleep`` (or a ``sleep`` imported bare) in code before a
#: ``#``: never a ``def`` line (a profile written with function lines) nor an awaited
#: sleep (``asyncio``'s, a coroutine). Ceiling: a ``sleep(`` inside a string literal reads
#: as a call.
_SLEEP_CALL = re.compile(r"^(?!\s*(?:async\s+)?def\s)[^#]*(?<![\w.])(?<!await )(?:time\.)?sleep\(")
#: What an inside item and a leaf name such a sleep as (:meth:`_Tally._sleep_key`).
_SLEEP_KEY = ("frame", "time.sleep", "")
#: A closure's own name worth printing: an identifier, not a compiler's ``func1``.
_CLOSURE_NAME_RE = re.compile(r"(?!func\d+$)[A-Za-z_$][\w$]*")
#: Languages whose folded frames are always nested functions (:meth:`_Tally._closure`).
_CLOSURE_LANGUAGES = frozenset({"javascript", "python", "go"})


def _sleeping_frames(
    run: ProfileRun,
    resolution: FrameResolution,
    read_lines: Callable[[str], Sequence[str] | None] | None,
) -> frozenset[int]:
    """The repo frames of a py-spy run whose executing line calls ``time.sleep``.

    py-spy without native frames shows no frame for a C call, so a thread
    sleeping in ``time.sleep`` called from a repo function shows that function as
    the stack's leaf, on the line of the call: as a leaf such a frame is waiting,
    never running its own code. Only py-spy's frames carry the executing line
    (pyinstrument's carry the function's first line, and show the sleep as a
    frame of its own). Ceiling: a line that also calls a C function before the
    sleep reads as sleeping in it too.
    """
    if run.tool_name != "py-spy" or read_lines is None:
        return frozenset()
    out = set()
    for hit in resolution.resolved:
        frame = run.frames[hit.index]
        if frame.language != "python" or frame.line < 1:
            continue
        lines = read_lines(hit.path)
        if lines and frame.line <= len(lines) and _SLEEP_CALL.search(lines[frame.line - 1]):
            out.add(hit.index)
    return frozenset(out)


#: Least share of the run a library must hold, with no repo frame on its stacks,
#: for the summary to name it (:attr:`ProfileConversion.unowned_libraries`):
#: ``status.REPO_BOUND``, the share under which faster code moves a run little.
UNOWNED_NAMED = 0.10
#: Packages the summary names at most.
UNOWNED_NAMES = 3

#: Least share of a main-thread profile handed off (:func:`handed_off_share`)
#: for ``perf profile`` to sample every thread and process: a tenth of the run,
#: work the size of a row worth reading that the main thread never ran. A
#: process's share bounds nothing (its children run alongside it), so the floor
#: is low. Ceiling: a fixed floor, set on two runs (a pool per call held 25% to
#: 28% in ``Thread.start``, forked workers 19%); a run that only shells out to
#: ``git`` past it costs one more run, and keeps its first profile.
HANDED_OFF = 0.10


def handed_off_share(run: ProfileRun) -> float:
    """Share of *run*'s weight blocked in an event loop's select or turn, on a
    result in flight on another thread or process (:func:`awaits_result`), or
    starting or waiting on another process (:func:`is_child_process_frame`).

    A profiler that samples one thread (pyinstrument) shows such a run as the
    loop, the wait or the fork; the work it waits on (``asyncio.to_thread``, an
    executor, a worker process) ran on threads and in processes it never
    sampled. Read off frame names alone, as the conversion reads them, so it
    needs no index.
    """
    loop = [
        is_wait_frame(f) and f.function.rsplit(".", 1)[-1] in _LOOP_WAITS for f in run.frames
    ]
    elsewhere = [awaits_result(f) or is_child_process_frame(f) for f in run.frames]
    total = held = 0.0
    for stack in run.stacks:
        total += stack.weight
        if stack.frames and (loop[stack.frames[-1]] or any(elsewhere[i] for i in stack.frames)):
            held += stack.weight
    return held / total if total > 0 else 0.0


@dataclass(frozen=True)
class ProfileConversion:
    """The v1 document for one run and how its frames joined."""

    document: dict[str, Any]
    unit: str
    #: The run's whole weight, empty stacks included; None when ordering only.
    total: float | None
    #: Weight on stacks with a resolved production frame; None when ordering only.
    explained: float | None
    #: Frame-occurrence weight by outcome: ``resolved`` or the skip reason.
    frame_time: dict[str, float] = field(default_factory=dict)
    #: Self weight charged to no symbol: ``module_body`` or the innermost repo frame's skip reason.
    self_unattributed: dict[str, float] = field(default_factory=dict)
    #: Weight in production repo code itself, waits and libraries excluded.
    repo_self: float = 0.0
    #: Weight blocked in a wait frame.
    waits: float = 0.0
    #: Weight in library code (a dependency or the standard library) below the
    #: innermost repo frame.
    libraries: float = 0.0
    #: Weight starting or waiting on another process below the innermost repo
    #: frame (:func:`is_child_process_frame`): that process's own work is not in
    #: this profile. Overlaps ``waits``; not part of the four-way split.
    child_processes: float = 0.0
    #: Weight of threads parked waiting for work with no repo frame on the stack
    #: (a server's master, pool workers): outside ``total`` and every bucket.
    idle: float = 0.0
    #: Weight of stacks running managed code, from ``dotnet-trace``'s
    #: ``CPU_TIME`` leaves (native code, running or blocked, is the export's
    #: other leaf); None for a run without them.
    managed: float | None = None
    #: ``libraries`` weight on stacks with no repo frame at all, by the installed
    #: package (:func:`library_package`) of the outermost frame that names one: time
    #: no row holds (a library's own callbacks, work resumed after an ``await``).
    unowned_libraries: dict[str, float] = field(default_factory=dict)

    @property
    def explained_share(self) -> float | None:
        if self.total is None or self.explained is None:
            return None
        return self.explained / self.total if self.total > 0 else None

    def share(self, value: float) -> float | None:
        """*value* over the run's weight, rounded; None for an empty run."""
        return round(value / self.total, 4) if self.total is not None and self.total > 0 else None

    def _idle_share(self) -> float | None:
        recorded = (self.total or 0.0) + self.idle
        return round(self.idle / recorded, 4) if self.total is not None and recorded > 0 else None

    @property
    def repo_frame_time(self) -> float:
        """Frame-occurrence weight under the checkout root, resolved or not."""
        return sum(v for k, v in self.frame_time.items() if k != "outside_root")

    @property
    def skip_rate(self) -> float | None:
        """Share of repo frame time that did not resolve; None with no repo frames or ordering-only."""
        if self.total is None:
            return None
        repo = self.repo_frame_time
        return (repo - self.frame_time.get("resolved", 0.0)) / repo if repo > 0 else None

    def _unowned_named(self) -> dict[str, float]:
        """The packages holding :data:`UNOWNED_NAMED` of the run with no repo frame
        on their stacks, costliest first, at most :data:`UNOWNED_NAMES`."""
        if not self.total:
            return {}
        ranked = sorted(self.unowned_libraries.items(), key=lambda kv: (-kv[1], kv[0]))
        # The cut on the exact share, so 9.996% is not rounded up into it.
        return {
            name: round(value / self.total, 4)
            for name, value in ranked[:UNOWNED_NAMES]
            if value / self.total >= UNOWNED_NAMED
        }

    def summary(self) -> dict[str, Any]:
        repo = self.repo_frame_time
        skipped = (
            {
                k: round(v / repo, 4)
                for k, v in sorted(self.frame_time.items(), key=lambda kv: -kv[1])
                if k not in ("resolved", "outside_root") and repo > 0
            }
            if self.total is not None
            else {}
        )
        share, rate = self.explained_share, self.skip_rate
        return {
            "total": self.total,
            "unit": self.unit,
            "repo_self_share": self.share(self.repo_self),
            "wait_share": self.share(self.waits),
            "library_share": self.share(self.libraries),
            "child_process_share": self.share(self.child_processes),
            # Only when some thread idled, so every other summary is unchanged:
            # idle time over all the time recorded, idle threads included.
            **({"idle_share": self._idle_share()} if self.idle else {}),
            **({"managed_share": self.share(self.managed)} if self.managed is not None else {}),
            # Only when a library holds that much with no repo frame, likewise.
            **({"unowned_libraries": unowned} if (unowned := self._unowned_named()) else {}),
            "explained_share": None if share is None else round(share, 4),
            "skip_rate": None if rate is None else round(rate, 4),
            "skipped_share_by_reason": skipped,
            "self_unattributed": (
                {
                    k: round(v / self.total, 4)
                    for k, v in sorted(self.self_unattributed.items())
                }
                if self.total is not None and self.total > 0
                else {}
            ),
            "symbols": len(self.document["symbols"]),
            # Samples in the whole run, when every stack counted them.
            "samples": self.document.get("total_samples"),
        }


def convert_profile(
    run: ProfileRun,
    *,
    root: str,
    symbols_by_file: Mapping[str, Sequence[IndexedSymbol]],
    dirty_paths: Collection[str] = (),
    origins: Mapping[str, str] | None = None,
    read_lines: Callable[[str], Sequence[str] | None] | None = None,
    value_kind: str | None = None,
    map_sources: bool = True,
    working_tree: Mapping[str, WorkingTreeFile] | None = None,
    changed_reason: SkipReason | None = None,
    jinja_setup: JinjaSetup | None = None,
) -> ProfileConversion:
    """*run*'s frames joined to the symbols at *root*, as a v1 profile document.

    The arguments after *run* are :func:`resolve_frames`'; *value_kind*
    (``cpu`` or ``wall``) overrides what the format says. The ingest path sets
    *map_sources* to False after mapping before loading original symbols.
    """
    kind = value_kind or run.value_kind
    if kind is None:
        raise EvidenceFormatError(
            "the profile does not say whether it timed CPU or wall-clock",
            "name the clock the profiler sampled: cpu or wall",
        )
    from .source_maps import remap_profile

    if map_sources:
        run = remap_profile(run, root=root, read_lines=read_lines, origins=origins,
                            dirty_paths=dirty_paths)
    run = accept_source_positions(run, root, symbols_by_file, dirty_paths, origins, read_lines)
    refuse_compiled_positions(run, root, read_lines, origins)
    resolution = resolve_frames(
        run.frames,
        root=root,
        symbols_by_file=symbols_by_file,
        dirty_paths=dirty_paths,
        origins=origins,
        read_lines=read_lines,
        working_tree=working_tree,
        changed_reason=changed_reason,
        jinja_setup=jinja_setup,
    )
    tally = _Tally(
        run.frames,
        resolution,
        origins or {},
        _sleeping_frames(run, resolution, read_lines),
        # py-spy samples every thread of each process it reads.
        threads_sampled=run.tool_name == "py-spy",
        processes_sampled=(run.processes or 1) > 1,
    )
    for stack in run.stacks:
        tally.add(stack)
    counted = any(s.samples is not None for s in run.stacks)
    entries = tally.entries(counted=counted)
    skipped = Counter(run.skipped)
    for reason, count in resolution.skipped.items():
        skipped[_OUTSIDE if reason == "outside_root" else reason] += count
    document: dict[str, Any] = {
        "format": EVIDENCE_FORMAT,
        "kind": "profile",
        "value_kind": kind,
        "unit": run.unit,
        **(
            {}
            if run.ordering_only
            else {
                "total": tally.total,
                "explained": tally.explained,
                "repo_self": tally.buckets["repo_self"],
                "waits": tally.buckets["waits"],
                "libraries": tally.buckets["libraries"],
            }
        ),
        "skipped": dict(sorted(skipped.items())),
        "symbols": entries,
    }
    # The run's sample count only when every stack counted its samples: a
    # partial count would put the wrong ``n`` under every share's interval.
    if not run.ordering_only and run.stacks and all(s.samples is not None for s in run.stacks):
        document["total_samples"] = tally.samples
    if run.tool_name:
        document["tool"] = {"name": run.tool_name, "version": run.tool_version}
    return ProfileConversion(
        document,
        run.unit,
        None if run.ordering_only else tally.total,
        None if run.ordering_only else tally.explained,
        dict(tally.frame_time),
        dict(tally.self_unattributed),
        tally.buckets["repo_self"],
        tally.buckets["waits"],
        tally.buckets["libraries"],
        tally.child_processes,
        tally.idle,
        tally.managed if tally.thread_time else None,
        dict(tally.unowned_libraries),
    )


def _library_marks(
    frames: Sequence[ProfileFrame], library: Sequence[bool], unmaintained: Sequence[bool]
) -> tuple[list[str | None], list[bool]]:
    """Per frame, the installed package a library frame names (any language), for
    the library time no repo frame holds; and whether an unmaintained frame is a
    deep copy (``next_step.LIBRARY_COPIES``), which names a callee's leaf."""
    packages = [library_package(f) if lib else None for f, lib in zip(frames, library, strict=True)]
    copies = [
        un and f.function.rsplit(".", 1)[-1] in LIBRARY_COPIES
        for f, un in zip(frames, unmaintained, strict=True)
    ]
    return packages, copies


class _Tally:
    """Per-symbol inclusive and self weight, the run's split and frame time over the stacks."""

    def __init__(
        self,
        frames: Sequence[ProfileFrame],
        resolution: FrameResolution,
        origins: Mapping[str, str],
        sleeps: frozenset[int] = frozenset(),
        *,
        threads_sampled: bool = False,
        processes_sampled: bool = False,
    ) -> None:
        self._reasons = resolution.reasons
        #: Whether the run sampled every thread of its process (py-spy does), and
        #: every process it started: a wait on their work is then not this run's
        #: time spent waiting (:meth:`_handed_off`).
        self._threads_sampled = threads_sampled
        self._processes_sampled = processes_sampled
        #: Repo frames that, as a stack's leaf, sleep in C (:func:`_sleeping_frames`).
        self._sleeps = sleeps
        self._thread_start = [_named_in(f, THREAD_STARTS) for f in frames]
        self._puts = [f.function.rsplit(".", 1)[-1] == "put" for f in frames]
        # Per frame, once: nobody here maintains it, it is a library, it blocks.
        self._unmaintained = [r in _UNMAINTAINED for r in self._reasons]
        self._library = [is_library_frame(f, r) for f, r in zip(frames, self._reasons, strict=True)]
        self._wait = [is_wait_frame(f) for f in frames]
        self._idle_leaf = [is_idle_leaf(f) for f in frames]
        self._awaits = [awaits_result(f) for f in frames]
        self._clr_park = [_clr_parks(f) for f in frames]
        self._clr_loop = [_clr_in(f, _CLR_PARKS) for f in frames]
        self._clr_busy = [_clr_in(f, _CLR_CONTENTION) for f in frames]
        self._clr_work = [_clr_managed_work(f) for f in frames]
        # The thread-time leaves only in a run with .NET frames: another
        # format's frame named ``CPU_TIME`` is that frame.
        clr_run = any(f.language == "csharp" for f in frames)
        self._time_leaf = [clr_run and is_clr_time_leaf(f) for f in frames]
        self._library = _with_clr_libraries(frames, self._reasons, self._library)
        # A .NET frame of one of the checkout's own assemblies, joined or not.
        self._clr_own = [
            clr_module(f) is not None and not lib
            for f, lib in zip(frames, self._library, strict=True)
        ]
        self._awaits_thread = [_named_in(f, _THREAD_RESULT_WAITS) for f in frames]
        self._python_worker = [
            any(part in _rooted(f.path) for part in _PYTHON_WORKER_PATHS) for f in frames
        ]
        self._child = [is_child_process_frame(f) for f in frames]
        self._sync_spawn = [is_node_sync_spawn(f) for f in frames]
        self._import = [is_import_frame(f) for f in frames]
        self._native = [is_native_frame(f) for f in frames]
        self._python = [f.language == "python" for f in frames]
        # Per frame: the installed Python package it runs in (``site-packages``;
        # the standard library, frozen modules and paths elsewhere are never
        # judged: a C accelerator or a second spelling of the package could hide
        # its use), and whether it is a module body. An installed function named
        # like import machinery (``import_module``) is the package's own code.
        self._package = [
            _written_name(package_name(f.path))
            if (lib or imp) and py and _INSTALLED_RE.search(f.path.replace("\\", "/"))
            else None
            for f, lib, imp, py in zip(
                frames, self._library, self._import, self._python, strict=True
            )
        ]
        self._installed = {p for p in self._package if p is not None}
        self._library_package, self._copies = _library_marks(
            frames, self._library, self._unmaintained
        )
        self.unowned_libraries: Counter[str] = Counter()
        self._module_body = [f.function == MODULE_FUNCTION for f in frames]
        #: Packages some stack entered from code, not from the import loading them.
        self._called: set[str] = set()
        #: Module rows some stack reached through import machinery (not the entry script).
        self._imported_rows: set[str] = set()
        self._frames = frames
        self._resolved = {r.index: r for r in resolution.resolved}
        self._nested = resolution.nested
        self._origins = origins
        #: Per row id, its file and symbol (None for a module body's or a template line's row).
        self._symbols: dict[str, tuple[str, IndexedSymbol | None]] = {}
        #: Per template line's row id, the template line.
        self._templates: dict[str, int] = {}
        self._inclusive: defaultdict[str, float] = defaultdict(float)
        self._own: defaultdict[str, float] = defaultdict(float)
        self._inclusive_n: Counter[str] = Counter()
        self._own_n: Counter[str] = Counter()
        self._calls: Counter[str] = Counter()
        for r in resolution.resolved:
            if not r.folded and r.symbol is not None and r.index < len(frames):
                frame = frames[r.index]
                if frame.calls is not None:
                    self._calls[r.symbol.symbol_id] += frame.calls
        #: Per symbol, weight by callee key (``inside``) and by caller key (``drivers``).
        self._inside: dict[str, Counter[tuple[Any, ...]]] = {}
        self._inside_kinds: dict[tuple[str, tuple[Any, ...]], Counter[str]] = {}
        #: Per symbol and callee, weight by the stack's leaf frame, and each leaf's kind.
        self._leaves: dict[tuple[str, tuple[Any, ...]], Counter[tuple[Any, ...]]] = {}
        #: Per symbol and callee, weight by the closure it ran in (:meth:`_closure`).
        self._closures: dict[tuple[str, tuple[Any, ...]], Counter[tuple[Any, ...]]] = {}
        self._leaf_kind: dict[tuple[Any, ...], str] = {}
        self._drivers: dict[str, Counter[tuple[Any, ...]]] = {}
        #: What a callee or caller key is written as.
        self._named: dict[tuple[Any, ...], dict[str, Any]] = {}
        self.frame_time: defaultdict[str, float] = defaultdict(float)
        #: Self weight whose innermost repo frame has no symbol row, by why.
        self.self_unattributed: defaultdict[str, float] = defaultdict(float)
        #: The run's weight in ``repo_self``, ``waits`` and ``libraries``.
        self.buckets: Counter[str] = Counter({"repo_self": 0.0, "waits": 0.0, "libraries": 0.0})
        self.child_processes = 0.0
        self.idle = 0.0
        #: Weight on ``dotnet-trace``'s ``CPU_TIME`` leaves, and whether any stack had a time leaf.
        self.managed = 0.0
        self.thread_time = False
        self.total = 0.0
        self.explained = 0.0
        self.samples = 0

    def _production(self, path: str) -> bool:
        return (self._origins.get(path) or path_origin(path)) == "production"

    def _rows_on(self, frames: tuple[int, ...]) -> list[str | None]:
        """Per stack position, the row a maintained repo frame is charged to: its
        symbol's, or for a Python module body its own import row; a module-level
        lambda or comprehension belongs to the module body above it."""
        rows: list[str | None] = [None] * len(frames)
        module: str | None = None  # the module body directly above, if any
        for k, i in enumerate(frames):
            if self._unmaintained[i]:
                continue
            hit = self._resolved.get(i)
            if hit is not None and hit.template_line is not None:
                rows[k], module = template_row_id(hit.path, hit.template_line), None
            elif hit is None or (hit.symbol is None and not self._python[i]):
                module = None
            elif hit.symbol is not None:
                rows[k], module = hit.symbol.symbol_id, None
            elif hit.folded:
                # A module-level lambda or comprehension: import time inside an
                # import, but never a row of its own (one a function calls at
                # run time is not an import).
                rows[k] = module
            else:
                module = f"{hit.path}::{MODULE_FUNCTION}"
                rows[k] = module
        return rows

    def _counted(self, stack: Stack) -> bool:
        """Add *stack* to the run's total, or to ``idle`` when it is an idle thread
        (:meth:`_idle_stack`) or a thread's own loop parked waiting for work
        (:meth:`_parked_loop`): it ran nothing anybody asked for, so it is out
        of the total and dilutes no share, and adds to no row."""
        frames, weight = stack.frames, stack.weight
        if self._idle_stack(frames) or self._parked_loop(frames):
            self.idle += weight
            return False
        self.total += weight
        self.samples += stack.samples or 0
        if frames and self._time_leaf[frames[-1]]:
            self.thread_time = True
            self.managed += weight if self._frames[frames[-1]].function == CLR_CPU_LEAF else 0.0
        return True

    def add(self, stack: Stack) -> None:
        weight, samples = stack.weight, stack.samples or 0
        if not self._counted(stack):
            return
        # Per symbol on the stack: its outermost and innermost position.
        first: dict[str, int] = {}
        last: dict[str, int] = {}
        in_production = False
        rows = self._rows_on(stack.frames)
        for k, i in enumerate(stack.frames):
            hit = self._resolved.get(i)
            self.frame_time["resolved" if hit is not None else str(self._reasons[i])] += weight
            if hit is None:
                continue
            in_production = in_production or self._production(hit.path)
            sid = rows[k]
            if sid is not None:
                last[sid] = k
                if sid not in first:
                    first[sid] = k
                    self._symbols[sid] = (hit.path, hit.symbol)
                    if hit.template_line is not None:
                        self._templates[sid] = hit.template_line
                    self._inclusive[sid] += weight
                    self._inclusive_n[sid] += samples
        if in_production:
            self.explained += weight
        self._mark_calls(stack.frames, first)
        self._charge(stack.frames, rows, weight, samples, handed=stack.handed)
        if first and weight > 0:
            self._split(stack.frames, first, last, weight)

    def _mark_calls(self, frames: tuple[int, ...], first: dict[str, int]) -> None:
        """The Python packages *frames* run as a call, and the module rows they reach
        through an import.

        A module row is reached through an import when the frame directly above
        its module body is import machinery (a script ``runpy`` runs is not).
        A package's frame is a call when its own module body is not above it (with
        no repo frame in between) and
        the frame that entered the package (the one above its topmost frame in a
        row of its frames) is code, not import machinery: ``from dateutil import
        parser`` runs ``dateutil.__getattr__`` from the importer, which is loading,
        not use. A call from another module's top level (``log =
        structlog.get_logger()``) is use: that import needs the package. Machinery
        is the interpreter's (the standard library, ``importlib``): an installed
        package's own function that only shares a machinery name
        (``import_module``) enters the next package as a call
        (:meth:`_enters_as_call`).
        """
        loading: set[str] = set()
        above: int | None = None
        for i in frames:
            if not self._unmaintained[i]:
                # Repo code running under a package's import and calling back into
                # it is use, not that package loading itself.
                loading.clear()
            package = self._package[i]
            if package is not None:
                if self._module_body[i]:
                    loading.add(package)
                elif package not in loading and self._enters_as_call(package, above):
                    self._called.add(package)
            above = i
        self._imported_rows.update(
            sid
            for sid, at in first.items()
            if at > 0
            and self._import[frames[at - 1]]
            and self._symbols[sid][1] is None
            and sid not in self._templates
        )

    def _enters_as_call(self, package: str, above: int | None) -> bool:
        """Whether the frame *above* a frame of *package* enters it as a call: it
        is not the package itself and not the interpreter's import machinery."""
        if above is None:
            return True
        if self._package[above] == package:
            return False
        return self._package[above] is not None or not self._import[above]

    def _split(
        self, frames: tuple[int, ...], first: dict[str, int], last: dict[str, int], weight: float
    ) -> None:
        """*weight* to each symbol's callee below its innermost position and its caller
        above its outermost (``inside`` and ``drivers``, see the module docstring)."""
        n = len(frames)
        # The maintained repo frame next below and next above each position (n, -1: none).
        below, above = [n] * n, [-1] * n
        at = n
        for k in range(n - 1, -1, -1):
            below[k] = at
            if not self._unmaintained[frames[k]]:
                at = k
        at = -1
        for k in range(n):
            above[k] = at
            if not self._unmaintained[frames[k]]:
                at = k
        for sid, k in last.items():
            module = self._symbols[sid][1] is None and sid not in self._templates
            if module:
                key, kind = self._imported(frames, first[sid])
            else:
                key, kind = self._callee(frames, k, below[k])
                self._note_closure(frames, sid, first[sid], key, weight)
            self._inside.setdefault(sid, Counter())[key] += weight
            self._inside_kinds.setdefault((sid, key), Counter())[kind] += weight
            # A module's imports are named by package, a repo module a function
            # imports by path; the frame an import ended in says nothing about
            # what to do.
            if kind != "own" and not module and key[0] != "imports":
                leaf = self._leaf_key(self._leaf_at(frames, k, below[k]))
                self._leaves.setdefault((sid, key), Counter())[leaf] += weight
        for sid, k in first.items():
            prev = self._driver_at(frames, sid, above, above[k])
            if prev >= 0:
                key = self._driver_key(frames, prev)
            elif k > 0:
                key = self._frame_key(frames[k - 1])
            else:
                continue
            self._drivers.setdefault(sid, Counter())[key] += weight

    def _callee(self, frames: tuple[int, ...], k: int, nxt: int) -> tuple[tuple[Any, ...], str]:
        """The callee below position *k* and its kind; *nxt* is the next repo frame below."""
        if k >= self._innermost(frames):
            if k == len(frames) - 1 and frames[k] in self._sleeps:
                return self._sleep_key(), "wait"
            key = ("own",)
            self._named.setdefault(key, {"name": "(own code)"})
            return key, "own"
        if nxt == k + 1:
            return self._repo_key(frames[nxt], callee=True)
        # The unmaintained frames down to the next repo frame, or to the leaf.
        segment = frames[k + 1 : nxt]
        if (
            nxt < len(frames)
            and self._calls_imports(frames[k])
            and self._repo_module(frames[nxt])
            and self._imports_through(segment)
        ):
            # An import of a module of this checkout the function's call started
            # (:meth:`_import_owner`): named by the module, as an import row names
            # the repo modules it imports.
            path = self._resolved[frames[nxt]].path
            key: tuple[Any, ...] = ("imports", path)
            self._named.setdefault(key, {"name": path})
            return key, "import"
        return self._frame_key(segment[0]), self._unmaintained_kind(segment)

    def _leaf_at(self, frames: tuple[int, ...], k: int, nxt: int) -> int:
        """The frame the stack ends in for the callee of position *k*, or the deep
        copy it runs (:meth:`_copy_below`)."""
        copy = self._copy_below(frames, k, nxt)
        return frames[self._innermost(frames)] if copy is None else copy

    def _copy_below(self, frames: tuple[int, ...], k: int, nxt: int) -> int | None:
        """The outermost deep copy (``next_step.LIBRARY_COPIES``) the callee of position
        *k* runs below itself, before the next repo frame *nxt*; ``None`` when there is
        none. A recursive copy's stacks end in its own helpers (arktype's ``_clone``),
        so the copy names the leaf instead. The callee's own recursion is not one, nor
        is a copy whose stack goes on into repo code (a customizer it calls back)."""
        segment = frames[k + 1 : nxt]
        if len(segment) < 2 or nxt < len(frames):
            return None
        callee = self._frames[segment[0]]
        copy = next(
            (
                i
                for i in segment[1:]
                if self._copies[i]
                and (self._frames[i].function, self._frames[i].path)
                != (callee.function, callee.path)
            ),
            None,
        )
        # Only when the stack ends in the copy's own file or a built-in: a callback
        # into other code (another package's customizer, ``__deepcopy__``) is that
        # code's time.
        end = frames[self._innermost(frames)]
        leaf = self._frames[end]
        if copy is None or not (leaf.path == self._frames[copy].path or self._native[end]):
            return None
        return copy

    def _innermost(self, frames: tuple[int, ...]) -> int:
        """The position of the stack's innermost real frame: ``dotnet-trace``'s
        ``CPU_TIME`` or ``UNMANAGED_CODE_TIME`` leaf says how the frame above it
        ran, so that frame's time is its own."""
        last = len(frames) - 1
        return last - 1 if last > 0 and self._time_leaf[frames[last]] else last

    def _imported(self, frames: tuple[int, ...], k: int) -> tuple[tuple[Any, ...], str]:
        """What the import whose row is at position *k* spent this stack on: the
        first thing below it that is not import machinery (a repo module it
        imports by path, a library by top-level package, a repo function, a wait
        or a built-in called from top-level code); else the module's own code when
        the stack ends in it, or the import machinery it ends in."""
        own = self._resolved[frames[k]].path
        machinery: int | None = None
        for i in frames[k + 1 :]:
            if not self._unmaintained[i]:
                hit = self._resolved.get(i)
                if hit is None or hit.symbol is not None:
                    return self._repo_key(i, callee=True)
                if hit.folded or not self._python[i] or hit.path == own:
                    # A module-level lambda, a non-Python initializer (no row) or this
                    # module again (a reload): the module's own code.
                    machinery = None
                    continue
                child: tuple[Any, ...] = ("imports", hit.path)
                self._named.setdefault(child, {"name": hit.path})
                return child, "import"
            elif self._wait[i]:
                return self._frame_key(i), "wait"
            elif self._import[i]:
                machinery = i if machinery is None else machinery
            elif self._native[i]:
                if machinery is None:
                    return self._frame_key(i), "native"
            else:
                name = _written_name(package_name(self._frames[i].path))
                key: tuple[Any, ...] = ("package", name)
                self._named.setdefault(key, {"name": name})
                return key, "library"
        if machinery is None:
            key = ("own",)
            self._named.setdefault(key, {"name": "(own code)"})
            return key, "own"
        return self._frame_key(machinery), "import"

    def _unmaintained_kind(self, segment: Sequence[int]) -> str:
        """A run of frames nobody here maintains: a wait or an import anywhere in it,
        else what its first frame is: ``native`` for the runtime or a built-in
        (:func:`is_native_frame`, which takes an unqualified pathless name for one), so a
        qualified pathless name the split cannot place (:func:`is_library_frame`) still
        reads as ``library``."""
        if any(self._wait[i] for i in segment):
            return "wait"
        if any(self._import[i] for i in segment):
            return "import"
        first = segment[0]
        return "native" if self._native[first] and not self._library[first] else "library"

    def _leaf_key(self, index: int) -> tuple[Any, ...]:
        """The frame a stack ended in, keyed like a callee, with its kind kept once."""
        if index in self._sleeps:
            return self._sleep_key()
        if not self._unmaintained[index]:
            key, kind = self._repo_key(index, callee=True)
        else:
            key, kind = self._frame_key(index), self._unmaintained_kind((index,))
        self._leaf_kind.setdefault(key, kind)
        return key

    def _sleep_key(self) -> tuple[Any, ...]:
        """The C sleep a repo frame's line calls (:func:`_sleeping_frames`), named as a wait."""
        self._named.setdefault(_SLEEP_KEY, {"name": "time.sleep"})
        self._leaf_kind.setdefault(_SLEEP_KEY, "wait")
        return _SLEEP_KEY

    def _frame_key(self, index: int) -> tuple[Any, ...]:
        """A frame the index holds no symbol for, by its name and file."""
        frame = self._frames[index]
        key = ("frame", frame.function, frame.path)
        if key not in self._named:
            self._named[key] = {"name": _written_name(frame.function or frame.path or "(unknown)")}
        return key

    def _driver_key(self, frames: tuple[int, ...], at: int) -> tuple[Any, ...]:
        """The caller key of the maintained repo frame at position *at*.

        A ``nested_def`` frame (:attr:`FrameResolution.nested`) passes through to
        the function it is written in when that function's own frame (not a frame
        folded into it) is above it on this stack: the nested def runs while the
        function that wrote it is still running (``run_async(_do())``). A
        decorator's wrapper, run after the decorator returned, has no such frame
        above it and keeps its own name; so does a closure the function returned.
        """
        nested = self._nested.get(frames[at])
        if (
            nested is not None
            and nested.symbol is not None
            and self._running(frames[:at], nested.symbol)
        ):
            return self._symbol_key(nested.path, nested.symbol)
        key, _ = self._repo_key(frames[at], callee=False)
        return key

    def _driver_at(self, frames: tuple[int, ...], sid: str, above: list[int], prev: int) -> int:
        """The position of *sid*'s driver, *prev* (the repo frame above it), or for
        a template line the code that rendered it: the templates around it (a
        base layout, an include, joined or not) are that render."""
        if sid in self._templates:
            while prev >= 0 and self._is_template(frames[prev]):
                prev = above[prev]
        return prev

    def _is_template(self, index: int) -> bool:
        """A template's frame: joined to its line, or one whose line did not map."""
        hit = self._resolved.get(index)
        if hit is not None:
            return hit.template_line is not None
        return self._reasons[index] == "unmapped_template"

    def _running(self, frames: tuple[int, ...], symbol: IndexedSymbol) -> bool:
        """Whether one of *frames* is *symbol*'s own frame, not one folded into it."""
        hits = (self._resolved.get(i) for i in frames)
        return any(
            h is not None and not h.folded and h.symbol is not None and h.symbol.symbol_id == symbol.symbol_id
            for h in hits
        )

    def _note_closure(
        self, frames: tuple[int, ...], sid: str, at: int, key: tuple[Any, ...], weight: float
    ) -> None:
        """*weight* to the closure *sid*'s callee *key* ran in on this stack, if any."""
        closure = self._closure(frames, sid, at)
        if closure is not None:
            self._closures.setdefault((sid, key), Counter())[closure] += weight

    def _closure(self, frames: tuple[int, ...], sid: str, at: int) -> tuple[Any, ...] | None:
        """The closure *sid*'s time ran in on this stack, as ``(line, name)``, or None.

        One when *sid*'s outermost frame (position *at*) is a frame folded into
        it (a closure, lambda or nested function with no symbol of its own) and
        the function's own frame is nowhere on the stack: it runs while the
        function that wrote it is not running (after it returned, as a callback
        a library calls, a decorator's wrapper or a goroutine, or on another
        thread or task while it waits), so its time is not that function's work. *line* is the closure's start where the format
        records it (a V8 frame's line, Go's ``s=``), *name* its own name when it
        has one (``setState``, ``wrapper``; not ``func1`` or ``<lambda>``).
        Only JavaScript, Python and Go fold nothing but nested functions; a
        C++ implicit constructor or a JVM bridge folds too, so those languages
        never count here.

        Ceiling: a profiler that cuts a deep stack's root side (a depth cap)
        can drop the function's own frame from a stack where it was running,
        and such a stack reads as a closure. V8 and Bun keep whole stacks;
        Go's pprof keeps up to its depth limit. Upgrade path: a format flag
        for truncated stacks, which then never count.
        """
        hit = self._resolved.get(frames[at])
        symbol = self._symbols[sid][1]
        frame = self._frames[frames[at]]
        if hit is None or not hit.folded or symbol is None or frame.language not in _CLOSURE_LANGUAGES:
            return None
        if self._running(frames, symbol):
            return None
        line = frame.line if frame.language == "javascript" else frame.start_line
        name = frame.function.rsplit(".", 1)[-1]
        return (line or None, name if _CLOSURE_NAME_RE.fullmatch(name) else None)

    def _symbol_key(self, path: str, symbol: IndexedSymbol) -> tuple[Any, ...]:
        key = ("symbol", symbol.symbol_id)
        self._named.setdefault(
            key, {"name": symbol.qualified_name, "path": path, "line": symbol.start_line}
        )
        return key

    def _repo_key(self, index: int, *, callee: bool) -> tuple[tuple[Any, ...], str]:
        """A maintained repo frame: its symbol, its file's module body (an import when
        it is a callee) or, unresolved, its name; with the kind it has as a callee."""
        hit = self._resolved.get(index)
        if hit is None:
            return self._frame_key(index), "repo"
        if hit.template_line is not None:
            key: tuple[Any, ...] = ("template", hit.path, hit.template_line)
            self._named.setdefault(
                key,
                {"name": f"{hit.path}:{hit.template_line}", "path": hit.path, "line": hit.template_line},
            )
            return key, "repo"
        if hit.symbol is None:
            key = ("module", hit.path)
            self._named.setdefault(key, {"name": "<module>", "path": hit.path})
            return key, "import" if callee else "repo"
        return self._symbol_key(hit.path, hit.symbol), "repo"

    def _top(self, weights: Counter[tuple[Any, ...]] | None, sid: str) -> list[tuple[Any, float]]:
        """The :data:`TOP_SPLIT` heaviest keys of *weights*, each with its share of *sid*'s
        inclusive weight."""
        total = self._inclusive[sid]
        if not weights or total <= 0:
            return []
        ranked = sorted(weights.items(), key=lambda kv: (-kv[1], repr(kv[0])))[:TOP_SPLIT]
        return [(key, round(min(w / total, 1.0), 4)) for key, w in ranked]

    def inside(self, sid: str) -> list[dict[str, Any]]:
        """*sid*'s ``inside``: ``name``, ``kind`` and ``share`` per callee, and the
        callee's heaviest ``leaf`` (``name``, ``kind``, ``share``) when the stacks
        under it end somewhere else than the callee itself."""
        out = []
        for key, share in self._top(self._inside.get(sid), sid):
            item: dict[str, Any] = {
                "name": self._named[key]["name"],
                "kind": min(self._inside_kinds[(sid, key)].items(), key=lambda kv: (-kv[1], kv[0]))[
                    0
                ],
                "share": share,
            }
            if (
                key[0] == "package"
                and key[1] in self._installed
                and key[1] not in self._called
                and sid in self._imported_rows
                and item["kind"] == "library"
            ):
                item["called"] = False
            leaves = self._leaves.get((sid, key))
            if leaves:
                (leaf, weight), *_ = sorted(leaves.items(), key=lambda kv: (-kv[1], repr(kv[0])))
                if leaf != key:
                    item["leaf"] = {
                        "name": self._named[leaf]["name"],
                        "kind": self._leaf_kind[leaf],
                        "share": round(min(weight / self._inclusive[sid], 1.0), 4),
                    }
            closure = self._closure_item(sid, key)
            if closure is not None:
                item["closure"] = closure
            out.append(item)
        return out

    def _closure_item(self, sid: str, key: tuple[Any, ...]) -> dict[str, Any] | None:
        """The ``closure`` of *sid*'s callee *key*: the share of *sid*'s time that
        reached it from closures running while *sid* is not (:meth:`_closure`),
        with the closure's ``line`` and ``name`` when one closure holds it all and
        they are known, ``several`` when more than one does."""
        closures = self._closures.get((sid, key))
        if not closures:
            return None
        share = round(min(sum(closures.values()) / self._inclusive[sid], 1.0), 4)
        if len(closures) > 1:
            return {"share": share, "several": True}
        ((line, name),) = closures
        return {
            **({"line": line} if line is not None else {}),
            **({"name": name} if name is not None else {}),
            "share": share,
        }

    def drivers(self, sid: str) -> list[dict[str, Any]]:
        """*sid*'s ``drivers``: ``function`` (with ``path`` and ``line`` in the repo) and ``share``."""
        out = []
        for key, share in self._top(self._by_template(self._drivers.get(sid)), sid):
            named = self._named[key]
            driver: dict[str, Any] = {"function": named["name"], "share": share}
            for name in ("path", "line"):
                if named.get(name) is not None:
                    driver[name] = named[name]
            out.append(driver)
        return out

    def _by_template(
        self, weights: Counter[tuple[Any, ...]] | None
    ) -> Counter[tuple[Any, ...]] | None:
        """*weights* (a row's callers) with the lines of each template that holds
        two or more of them merged into one caller, so the template competes for
        :data:`TOP_SPLIT` with its summed weight. Each stack drives a row through
        one caller, so the sum is the share of the row's time that template drove.

        The merged caller is named ``<path>:<line>,<line>`` by its heaviest
        :data:`TOP_SPLIT` lines (ascending, ``(+N lines)`` past them) and placed at
        its heaviest line. A template that drives through one line keeps that
        line's own caller, and *weights* with no such template come back as given.
        """
        lines: defaultdict[str, list[tuple[Any, ...]]] = defaultdict(list)
        for key in weights or ():
            if key[0] == "template":
                lines[key[1]].append(key)
        merged = {path: keys for path, keys in lines.items() if len(keys) > 1}
        if weights is None or not merged:
            return weights
        out = Counter(
            {k: w for k, w in weights.items() if k[0] != "template" or k[1] not in merged}
        )
        for path, keys in merged.items():
            ranked = sorted(keys, key=lambda k: (-weights[k], k[2]))
            out[self._template_key(path, [k[2] for k in ranked])] = sum(weights[k] for k in keys)
        return out

    def _template_key(self, path: str, lines: list[int]) -> tuple[Any, ...]:
        """The caller key of *path*'s *lines* (heaviest first) driving as one."""
        shown = ",".join(str(line) for line in sorted(lines[:TOP_SPLIT]))
        rest = len(lines) - TOP_SPLIT
        name = f"{path}:{shown}" + (f" (+{rest} lines)" if rest > 0 else "")
        key = ("templates", path, name, lines[0])
        self._named.setdefault(key, {"name": name, "path": path, "line": lines[0]})
        return key

    def _charge(
        self,
        frames: tuple[int, ...],
        rows: list[str | None],
        weight: float,
        samples: int,
        *,
        handed: bool = False,
    ) -> None:
        """Self time to the innermost maintained repo frame, and the stack's bucket.

        A *handed* stack (:attr:`~.profile_formats.model.Stack.handed`) that
        waits, or blocks on a child process it started synchronously
        (:func:`is_node_sync_spawn`), counts in no bucket and charges no self
        time: another profile of the run was busy meanwhile, and that work is
        on its own stacks, as :meth:`_handed_off` reads a Python wait.
        Ceiling: which run the thread waits on is not on its stack (a V8
        thread waiting on its worker is a bare ``(idle)``), so a wait on
        anything else while another profiled process or thread ran is left
        out too.
        """
        # The innermost frame somebody here maintains, and what runs below it.
        at = next(
            (k for k in range(len(frames) - 1, -1, -1) if not self._unmaintained[frames[k]]), None
        )
        tail = frames if at is None else frames[at + 1 :]
        if handed and any(self._wait[i] or self._sync_spawn[i] for i in tail):
            return
        # Only under a repo frame: a worker's own idle stacks (parked in its
        # pool's queue, no repo frame) are not this process waiting on another.
        if at is not None and any(self._child[i] for i in tail):
            self.child_processes += weight
        if any(self._wait[i] for i in tail) or (frames and frames[-1] in self._sleeps):
            if not self._handed_off(tail):
                self.buckets["waits"] += weight
            return
        owner = None if at is None or rows[at] is None else self._import_owner(frames, at)
        bucket = self._bucket(frames, at, owner)
        if bucket is not None:
            self.buckets[bucket] += weight
        if at is None:
            if bucket == "libraries":
                self._charge_unowned(frames, weight)
            return
        innermost = frames[at]
        hit = self._resolved.get(innermost)
        sid = rows[at]
        if sid is not None:
            charged = sid if owner is None else rows[owner]
            self._own[charged] += weight
            self._own_n[charged] += samples
        elif hit is None or (hit.symbol is None and hit.template_line is None):
            # A Go package initializer or a JavaScript module wrapper has no
            # row (a Python module body does: ``<path>::<module>``), so its own
            # time is counted here, never dropped. Such a body has no import
            # owner, so the split counts it with the rest.
            why = "module_body" if hit is not None else str(self._reasons[innermost])
            self.self_unattributed[why] += weight

    def _charge_unowned(self, frames: tuple[int, ...], weight: float) -> None:
        """Library time with no repo frame, to the outermost frame's installed
        package: the library the program handed the work to, not the ones it
        calls in turn; the runtime and standard library above it (a microtask
        queue, ``Thread.run``) name no package. A stack that loads code (import
        machinery, a module body) is import time, never a library's work: calling
        the library less moves none of it."""
        if any(self._import[i] or self._module_body[i] for i in frames):
            return
        package = next((p for i in frames if (p := self._library_package[i]) is not None), None)
        if package is not None:
            self.unowned_libraries[package] += weight

    def _handed_off(self, tail: Sequence[int]) -> bool:
        """Whether a waiting stack waits on work the run sampled elsewhere: a result
        another thread computes (:data:`_THREAD_RESULT_WAITS`) in a run of every
        thread, or a Python worker process (:data:`_PYTHON_WORKER_PATHS`, a pool's
        or pytest-xdist's wait on its workers) in a run of several processes. A
        wait on a ``subprocess`` stays a wait: py-spy samples Python processes
        only, so a ``git`` or a compiler it waits on is in no profile. That work
        is on the other thread's or process's own stacks, so the wait counts in
        no bucket: as a wait it would count the same time twice, and read as I/O.
        A multiprocessing queue or pipe joins processes only, so in a run of
        several processes its wait is on another process too. A wait on
        anything else (I/O, a lock, a sleep, a thread's ``queue.Queue``) stays
        a wait.
        Ceiling: a future of a process pool reads as a thread's result, so a
        py-spy run without ``--subprocesses`` leaves its wait out too."""
        if self._threads_sampled and any(self._awaits_thread[i] for i in tail):
            return True
        return self._processes_sampled and any(self._python_worker[i] for i in tail)

    def _bucket(self, frames: tuple[int, ...], at: int | None, owner: int | None) -> str | None:
        """The split bucket of a stack that waits on nothing, given its innermost
        maintained repo frame's position *at* and its import's *owner*
        (:meth:`_import_owner`): ``repo_self``, ``libraries`` or ``None`` (the rest).

        An import a production function's call started is that function's self
        time on its row, so it is ``repo_self`` whatever it loads: through repo
        module bodies (*owner*), or straight from the function into the import
        machinery (a library it imports). Moving the import is a change to repo
        code, not calling a library less. A library a module body no function
        owns imports is that module's import time, counted with the module
        bodies in the rest: the time loads the library, and calling it less
        moves none of it.
        """
        if owner is not None or (at is not None and self._imports_from(frames, at)):
            return "repo_self"
        if self._module_imports(frames, at):
            return None
        tail = frames if at is None else frames[at + 1 :]
        if any(self._library[i] for i in tail):
            return "libraries"
        return "repo_self" if at is not None and self._production_code(frames[at]) else None

    def _production_code(self, index: int) -> bool:
        """Whether the frame at *index* is a production function or template line (a
        template line is repo code too; a module body is not)."""
        hit = self._resolved.get(index)
        return (
            hit is not None
            and (hit.symbol is not None or hit.template_line is not None)
            and self._production(hit.path)
        )

    def _imports_from(self, frames: tuple[int, ...], at: int) -> bool:
        """Whether the frame at *at* is a production function whose stack goes on,
        past any built-ins (cProfile's ``builtins.__import__``), straight into the
        interpreter's import machinery (:meth:`_interpreter_import`): an import its
        call started."""
        return self._imports_below(frames, at) and self._calls_imports(frames[at])

    def _module_imports(self, frames: tuple[int, ...], at: int | None) -> bool:
        """Whether the frame at *at* is a module body or a class body of this
        checkout whose stack goes on straight into the import machinery: an
        import it runs itself. A class body runs when its module is imported,
        not when anything calls it."""
        return (
            at is not None
            and (self._repo_module(frames[at]) or self._class_body(frames[at]))
            and self._imports_below(frames, at)
        )

    def _class_body(self, index: int) -> bool:
        """Whether the frame at *index* is a Python class body of this checkout (not
        a lambda or comprehension folded into the class, which runs when called).
        Ceiling: a class defined inside a function runs its body per call, and
        reads as import time here too."""
        hit = self._resolved.get(index)
        return (
            hit is not None
            and hit.symbol is not None
            and hit.symbol.kind == "class"
            and not hit.folded
            and self._python[index]
        )

    def _imports_below(self, frames: tuple[int, ...], at: int) -> bool:
        """Whether the stack goes on from position *at*, past any built-ins
        (cProfile's ``builtins.__import__``) and a library's lazy module
        ``__getattr__`` (``lib.x`` loading ``lib.x`` on first use), straight into
        the interpreter's import machinery (:meth:`_interpreter_import`)."""
        below = next(
            (i for i in frames[at + 1 :] if not self._native[i] and not self._lazy_getattr(i)),
            None,
        )
        return below is not None and self._interpreter_import(below)

    def _lazy_getattr(self, index: int) -> bool:
        """Whether the frame at *index* is a library package's module ``__getattr__``
        (PEP 562, in its ``__init__.py``): a lazy loader when the stack goes on into
        the import machinery (:meth:`_imports_below` asks only then). A qualified
        name (``Proxy.__getattr__``) is a method, never this. Ceiling: a class's
        ``__getattr__`` in an ``__init__.py`` whose profiler names it bare reads
        as one too."""
        frame = self._frames[index]
        return (
            self._python[index]
            and self._library[index]
            and frame.function == "__getattr__"
            and frame.path.replace("\\", "/").endswith("/__init__.py")
        )

    def _interpreter_import(self, index: int) -> bool:
        """Whether the frame at *index* is the interpreter's own import machinery:
        frozen ``importlib``, the standard library's ``importlib`` or Node's module
        loader. A function elsewhere that is only named like machinery (a plugin
        helper's ``import_module``) is that code's own work."""
        if not self._import[index] or self._package[index] is not None:
            return False
        path = self._frames[index].path.replace("\\", "/")
        stdlib = _STDLIB_RE.search(path)
        return (
            not path
            or path.startswith("<")
            or any(p in path for p in _IMPORT_PATHS)
            or (stdlib is not None and stdlib.group("top") == "importlib")
        )

    def _repo_module(self, index: int) -> bool:
        """Whether the frame at *index* is a Python module body of this checkout (a
        module row's own frame, not a module-level lambda folded into it)."""
        hit = self._resolved.get(index)
        return (
            hit is not None
            and hit.symbol is None
            and hit.template_line is None
            and not hit.folded
            and self._python[index]
        )

    def _imports_through(self, segment: Sequence[int]) -> bool:
        """Whether *segment* (the unmaintained frames between two repo frames) is an
        import and nothing else: the interpreter's import machinery, and the
        built-ins it runs. An installed package's function named like machinery (a
        plugin loader's ``import_module``) is that package's code, so it is not one."""
        machinery = [self._import[i] and self._package[i] is None for i in segment]
        return any(machinery) and all(
            m or self._native[i] for m, i in zip(machinery, segment, strict=True)
        )

    def _calls_imports(self, index: int) -> bool:
        """Whether the frame at *index* is a production function or method, the only
        frames an import they start is charged to (:meth:`_import_owner`)."""
        hit = self._resolved.get(index)
        return (
            hit is not None
            and hit.symbol is not None
            and hit.symbol.kind in CALLED_KINDS
            and self._production(hit.path)
        )

    def _import_owner(self, frames: tuple[int, ...], at: int) -> int | None:
        """The position of the production function whose call imported the module
        body at position *at*, through the module bodies importing one another in
        between; ``None`` when *at* is no module body or no function shows.

        Each step up must be an import and nothing else (:meth:`_imports_through`):
        a library frame in between (a plugin loader's ``EntryPoint.load``) means the
        profile does not show who asked for the module, and an import chain that
        starts at a module's top level (the entry script, a test module) or in a
        class body (run at import time, not called) has no function. A function of
        test or tooling code does not take the time either, so the production
        module row keeps it.
        """
        if not self._repo_module(frames[at]):
            return None
        above = self._importer(frames, at)
        while above is not None and self._repo_module(frames[above]):
            above = self._importer(frames, above)
        return above if above is not None and self._calls_imports(frames[above]) else None

    def _importer(self, frames: tuple[int, ...], k: int) -> int | None:
        """The position of the maintained repo frame above position *k*, when only an
        import runs between them (:meth:`_imports_through`); else ``None``."""
        above = k - 1
        while above >= 0 and self._unmaintained[frames[above]]:
            above -= 1
        if above < 0 or not self._imports_through(frames[above + 1 : k]):
            return None
        return above

    def _idle_stack(self, frames: tuple[int, ...]) -> bool:
        """Whether *frames* holds no maintained repo frame and is an idle thread
        (:meth:`_is_idle`)."""
        return all(self._unmaintained[i] for i in frames) and self._is_idle(frames)

    def _is_idle(self, frames: tuple[int, ...]) -> bool:
        """Whether a stack with no repo frame is a thread parked waiting for work
        (a server's master, an idle pool worker): no request waited on it.

        Python: its innermost frame parks it (:func:`is_idle_leaf`). .NET: it
        waits (:data:`CLR_WAITS`, or a runtime thread's own loop,
        :data:`_CLR_PARKS`) blocked in native code below the wait (a wait's
        own managed spin is running; a runtime thread's loop is parked either
        way), and no frame of the checkout's own assemblies (a closure
        that did not join) or lock contention on the stack; an ASP.NET Core
        request awaits its I/O without a thread, so such a thread serves no request. One waiting on another process or for a
        result in flight (a future, a join, a task) stays a wait, and so does
        V8's ``(idle)`` or a parked goroutine, which can be the program awaiting
        its own I/O."""
        if not frames or any(self._child[i] or self._awaits[i] for i in frames):
            return False
        if self._idle_leaf[frames[-1]]:
            return any(self._python[i] for i in frames)
        parked = [k for k, i in enumerate(frames) if self._clr_park[i]]
        if not parked or any(self._clr_own[i] or self._clr_busy[i] for i in frames):
            return False
        # Blocked in native code below the wait, not running the wait's own
        # managed spin; a runtime thread's own loop is parked either way.
        blocked = not self._leaf_runs_managed(frames) or self._clr_loop[frames[parked[-1]]]
        return blocked and not any(self._clr_work[i] for i in frames[parked[-1] + 1 :])

    def _leaf_runs_managed(self, frames: tuple[int, ...]) -> bool:
        """Whether *frames* ends in ``dotnet-trace``'s ``CPU_TIME`` leaf."""
        return self._time_leaf[frames[-1]] and self._frames[frames[-1]].function == CLR_CPU_LEAF

    def _parked_loop(self, frames: tuple[int, ...]) -> bool:
        """Whether a Python stack is a thread's own loop parked waiting for work
        (module docstring): its one maintained repo frame sits directly below a
        thread or greenlet start, and either a wait for work ends the stack below
        it (as :meth:`_is_idle` reads one) through wait frames only, or it is
        the leaf on a line calling a sleep (:func:`_sleeping_frames`). Work
        under the loop has another repo frame, a library frame or a non-wait
        leaf, and a ``put`` blocked on a full queue is backpressure, so neither
        reads as parked. Ceiling: a thread function that hands work to another
        thread and waits for the answer on a queue or an event of its own (not
        a future's result or a join) reads as parked too."""
        repo = [k for k, i in enumerate(frames) if not self._unmaintained[i]]
        if len(repo) != 1 or repo[0] == 0:
            return False
        k = repo[0]
        if not self._python[frames[k]] or not self._thread_start[frames[k - 1]]:
            return False
        tail = frames[k + 1 :]
        return self._waits_for_work(tail) if tail else frames[k] in self._sleeps

    def _waits_for_work(self, tail: Sequence[int]) -> bool:
        """Whether the frames below a thread's loop wait for work: an idle leaf
        reached through wait frames only, none a ``put``, a child process or a
        result in flight (:meth:`_parked_loop`)."""
        return (
            self._idle_leaf[tail[-1]]
            and all(self._wait[i] and not self._puts[i] for i in tail)
            and not any(self._child[i] or self._awaits[i] for i in tail)
        )

    def _location(self, sid: str) -> dict[str, Any]:
        """A row's ``function`` and ``line``: its symbol's, a template line's, or a module body's."""
        symbol = self._symbols[sid][1]
        if symbol is not None:
            return {"function": symbol.qualified_name, "line": symbol.start_line}
        if sid in self._templates:
            return {"function": TEMPLATE_FUNCTION, "line": self._templates[sid]}
        return {"function": MODULE_FUNCTION}

    def entries(self, *, counted: bool) -> list[dict[str, Any]]:
        """One v1 entry per symbol, costliest first: self, then inclusive."""
        order = sorted(self._symbols, key=lambda sid: (-self._own[sid], -self._inclusive[sid], sid))
        return [
            {
                "path": self._symbols[sid][0],
                **self._location(sid),
                "self": self._own[sid],
                "total": self._inclusive[sid],
                **(
                    {"self_samples": self._own_n[sid], "total_samples": self._inclusive_n[sid]}
                    if counted
                    else {}
                ),
                **({"inside": inside} if (inside := self.inside(sid)) else {}),
                **({"drivers": drivers} if (drivers := self.drivers(sid)) else {}),
                **({"calls": self._calls[sid]} if sid in self._calls else {}),
            }
            for sid in order
        ]


#: Named functions whose line must agree with the index before a run's
#: TypeScript positions are read as source positions: one could agree by chance.
MIN_AGREEING_TS_FUNCTIONS = 2


def accept_source_positions(
    run: ProfileRun,
    root: str,
    symbols_by_file: Mapping[str, Sequence[IndexedSymbol]],
    dirty_paths: Collection[str] = (),
    origins: Mapping[str, str] | None = None,
    read_lines: Callable[[str], Sequence[str] | None] | None = None,
) -> ProfileRun:
    """*run* with the TypeScript frames whose positions are the source's read as JavaScript.

    A runtime that runs TypeScript itself (Bun, Node's type stripping) reports
    each function where it starts in the ``.ts`` file; a tool that compiles it
    first (Vitest, Jest, ts-node) reports where it starts in its output, which
    names the same file. A file says which by its named functions: a frame
    whose name the index holds in that file agrees when an indexed function
    of that name starts on its line, disagrees when it lies outside every one,
    and decides nothing on another line inside one (a multi-line signature).
    A frame the index has no function for at its line (a ``const`` arrow
    nested in a function, which the index does not hold) agrees when
    *read_lines* shows its own name bound there with a function starting at
    its column (:func:`_bound_at`); that position singles it out, so it
    agrees even when a function or type member of the same name sits
    elsewhere in the file. A file is read as source when one of its frames
    agrees and none disagrees, and only when the run's agreeing frames name
    at least :data:`MIN_AGREEING_TS_FUNCTIONS` functions, or one of them is
    bound under a type annotation (``const f: T = (...) =>``): a compiler
    strips the annotation, so its output cannot put that function at that
    column. Every other TypeScript frame
    stays as it is: :func:`refuse_compiled_positions` refuses a run with none
    accepted, and the resolver skips the rest (``unsupported_language``).
    Only formats that give a column (a function's start, as V8 and Bun write
    it) qualify; files that differ from the index, and dependencies, are not
    read, and a dependency's frame is read as JavaScript once a file is
    accepted, so its time goes to its caller.
    """
    typescript = [f for f in run.frames if f.language == "typescript"]
    if not typescript or any(f.column is None for f in typescript):
        return run
    from repowise.core.frame_resolver import dirty_path_checker

    is_dirty = dirty_path_checker(root, dirty_paths)

    def index_path(frame: ProfileFrame) -> str | None:
        rel = _maintained_path(frame, root, is_dirty, origins)
        return _index_spelling(rel, symbols_by_file) if rel is not None else None

    accepted = _accepted_files(typescript, index_path, symbols_by_file, read_lines)
    if accepted is None:
        return run

    def read_as_source(frame: ProfileFrame) -> bool:
        # A dependency or a file outside the checkout is charged to its caller,
        # as a JavaScript one is; a maintained file only when it was vouched for.
        if _maintained_path(frame, root, is_dirty, origins) is None:
            return True
        return index_path(frame) in accepted

    frames = tuple(
        replace(f, language="javascript")
        if f.language == "typescript" and read_as_source(f)
        else f
        for f in run.frames
    )
    return replace(run, frames=frames)


def _index_spelling(rel: str, symbols_by_file: Mapping[str, Sequence[IndexedSymbol]]) -> str | None:
    """*rel* as the index spells it: exact, or case-folded on Windows, as the resolver reads it."""
    if rel in symbols_by_file:
        return rel
    if sys.platform != "win32":
        return None
    folded = rel.casefold()
    return next((p for p in symbols_by_file if p.casefold() == folded), None)


def _accepted_files(
    typescript: Sequence[ProfileFrame],
    index_path: Callable[[ProfileFrame], str | None],
    symbols_by_file: Mapping[str, Sequence[IndexedSymbol]],
    read_lines: Callable[[str], Sequence[str] | None] | None = None,
) -> set[str] | None:
    """The files one of whose frames agrees and none disagrees, or None when they
    name fewer than :data:`MIN_AGREEING_TS_FUNCTIONS` functions in all and none
    is bound under a type annotation (:func:`_bound_at`)."""
    agreeing, disagreeing = _file_verdicts(typescript, index_path, symbols_by_file, read_lines)
    accepted = {rel for rel in agreeing if rel not in disagreeing}
    typed = any(isinstance(v, _Bound) and v.typed for rel in accepted for v in agreeing[rel])
    if not typed and sum(len(agreeing[rel]) for rel in accepted) < MIN_AGREEING_TS_FUNCTIONS:
        return None
    return accepted


def _file_verdicts(
    typescript: Sequence[ProfileFrame],
    index_path: Callable[[ProfileFrame], str | None],
    symbols_by_file: Mapping[str, Sequence[IndexedSymbol]],
    read_lines: Callable[[str], Sequence[str] | None] | None,
) -> tuple[dict[str, set[str | _Bound]], set[str]]:
    """Per indexed file, what its frames agree on (:func:`_ts_position_verdict`),
    and the files one of whose frames disagrees."""
    agreeing: dict[str, set[str | _Bound]] = defaultdict(set)
    disagreeing: set[str] = set()
    texts: dict[str, Sequence[str] | None] = {}
    for frame in typescript:
        rel = index_path(frame)
        if rel is None:
            continue
        if rel not in texts:
            texts[rel] = read_lines(rel) if read_lines is not None else None
        verdict = _ts_position_verdict(frame, symbols_by_file[rel], texts[rel])
        if verdict is False:
            disagreeing.add(rel)
        elif verdict is not None:
            agreeing[rel].add(verdict)
    return agreeing, disagreeing


@dataclass(frozen=True)
class _Bound:
    """A frame's function found by its source line (:func:`_bound_at`): where it
    starts, and whether a type annotation stands between its name and ``=``."""

    line: int
    typed: bool


def _ts_position_verdict(
    frame: ProfileFrame, symbols: Sequence[IndexedSymbol], lines: Sequence[str] | None = None
) -> str | _Bound | bool | None:
    """The id of the function *frame* starts where, or its :class:`_Bound` when the
    source binds its name there; False when it lies outside every indexed function
    of its name, None when it says nothing (no function of its name, or a line
    inside one)."""
    named = [s for s in symbols if s.name == frame.function
             and s.kind in ("function", "method", "constructor")]
    starting = [s for s in named if s.start_line == frame.line]
    if starting:
        return starting[0].symbol_id
    bound = _bound_at(frame, lines)
    if bound is not None:
        return bound
    if not named:
        return None
    return None if any(s.start_line < frame.line <= s.end_line for s in named) else False


def _bound_at(frame: ProfileFrame, lines: Sequence[str] | None) -> _Bound | None:
    """The function *frame* names, found by its source line: ``const``, ``let`` or
    ``var`` binds the frame's own name on its line, optionally under a type
    annotation, and a function starts at its column right after the ``=``: an
    arrow function (its parameter list closes on the line and an ``=>``
    follows), or, after ``function``, the parameter list V8 starts it at,
    followed by its body. None when the line reads any other way (a call, a
    parenthesised value).
    """
    name, column = frame.function, frame.column
    if not name or not column or lines is None or not 1 <= frame.line <= len(lines):
        return None
    # V8 and Bun count columns in UTF-16 code units.
    units = lines[frame.line - 1].encode("utf-16-le")
    if (column - 1) * 2 > len(units):
        return None
    head = units[: (column - 1) * 2].decode("utf-16-le", errors="replace")
    tail = js_tail(lines, frame.line, column, units=units)
    bound = re.fullmatch(
        rf"\s*(?:export\s+)?(?:const|let|var)\s+{re.escape(name)}(?P<type>\s*:[^;]*?)?\s*=\s*"
        r"(?P<fn>(?:async\s+)?function\b\s*\*?\s*[\w$]*\s*)?",
        head,
    )
    if bound is None or not js_starts_function(tail, keyword=bound.group("fn") is not None):
        return None
    return _Bound(frame.line, bound.group("type") is not None)


def _maintained_path(
    frame: ProfileFrame,
    root: str,
    is_dirty: Callable[[str], bool],
    origins: Mapping[str, str] | None,
) -> str | None:
    """*frame*'s repo-relative file when it is unedited code maintained here, else None."""
    rel = next(iter(frame_paths([frame], root=root)), None)
    if rel is None or is_dirty(rel):
        return None
    origin = (origins or {}).get(rel) or path_origin(rel)
    return None if origin in ("vendored", "generated") else rel


#: What profiles TypeScript so its positions join, said wherever one cannot.
TS_PROFILE_RECIPE = (
    "run the TypeScript itself under a runtime that reports source positions: "
    "repowise perf profile -- bun <script>.ts, or node <script>.ts on Node 22.18 or later; "
    "or profile the compiled JavaScript next to its source maps"
)


def _charged_share(
    run: ProfileRun, root: str, compiled: Collection[int], origins: Mapping[str, str] | None
) -> float:
    """The share of *run*'s weight whose innermost maintained frame is one of *compiled*; 1 when it has none.

    That is the time the converter would charge those frames as their own (a
    dependency's time goes to its caller; checkout code they call keeps its
    own), which a skipped frame leaves unattributed.
    """
    total = sum(s.weight for s in run.stacks)
    if total <= 0:
        return 1.0
    maintained = set()
    for i, frame in enumerate(run.frames):
        rel = next(iter(frame_paths([frame], root=root)), None)
        if rel is not None and ((origins or {}).get(rel) or path_origin(rel)) not in ("vendored", "generated"):
            maintained.add(i)
    charged = 0.0
    for stack in run.stacks:
        inner = next((i for i in reversed(stack.frames) if i in maintained), None)
        if inner in compiled:
            charged += stack.weight
    return charged / total


def refuse_compiled_positions(
    run: ProfileRun,
    root: str,
    read_lines: Callable[[str], Sequence[str] | None] | None = None,
    origins: Mapping[str, str] | None = None,
) -> None:
    """Refuse a run whose checkout frames carry positions in compiled code.

    A run none of whose TypeScript files :func:`accept_source_positions`
    accepted has its lines and columns in compiled JavaScript, unless those
    frames are charged under ``status.REPO_BOUND`` of it (:func:`_charged_share`):
    below that share, repo code moves a run little, so the frames are skipped
    (``unsupported_language``, their time unattributed) and the rest joins. A
    TypeScript config a JavaScript CLI loads (Prisma 8's ``prisma.config.ts``,
    5% of ``contract emit``, all of it the modules its top level imports) is
    under it; a Vitest, Jest or ts-node run, whose checkout code is all
    compiled TypeScript, is charged nearly the whole run and refused. And a JavaScript file that names a source map (``//# sourceMappingURL=``) is
    build output: a bundle or a compiler's, whose positions belong to other
    files. Source maps are not read, so either refuses the run. A dependency
    (``node_modules``, a vendored or generated file by its stored
    ``code_origin`` in *origins*, else :func:`path_origin`) is charged to its
    caller and never checked. *read_lines* reads a repo-relative file;
    without it only TypeScript is checked.
    """
    from .status import REPO_BOUND

    compiled = {i for i, f in enumerate(run.frames)
                if f.language == "typescript" and frame_paths([f], root=root)}
    if (compiled and not _read_typescript(run, root)
            and _charged_share(run, root, compiled, origins) >= REPO_BOUND):
        raise EvidenceFormatError(
            "the profile names TypeScript files of this checkout, and too few of its functions "
            "start on the lines the index has to read its positions as the source's: a compiler "
            "ran them (Vitest, Jest and ts-node compile TypeScript first and report positions in "
            "their output), or too few named functions ran to check",
            TS_PROFILE_RECIPE,
        )
    if read_lines is None:
        return
    javascript = [f for f in run.frames if f.language == "javascript"]
    for rel in sorted(frame_paths(javascript, root=root)):
        if ((origins or {}).get(rel) or path_origin(rel)) in ("vendored", "generated"):
            continue
        lines = read_lines(rel)
        if lines is not None and _names_source_map(lines):
            raise EvidenceFormatError(
                f"the profile ran {rel}, which names a source map: it is bundled or "
                "compiled code, and its positions belong to other files",
                "profile the JavaScript sources themselves; positions in bundled or "
                "compiled code need source maps, which are not read",
            )


def _read_typescript(run: ProfileRun, root: str) -> bool:
    """Whether some checkout TypeScript file of *run* is read as source (accepted or mapped)."""
    from .profile_formats.model import frame_language

    joined = [f for f in run.frames if f.language == "javascript"
              and frame_language(f.path) == "typescript"]
    return bool(joined and frame_paths(joined, root=root))


#: A source map comment, which a compiler or bundler writes last in its output.
_SOURCE_MAP_RE = re.compile(r"^\s*//[#@]\s*sourceMappingURL=")


def _names_source_map(lines: Sequence[str]) -> bool:
    """Whether one of the last five non-blank lines is a source map comment."""
    tail = [ln for ln in reversed(lines) if ln.strip()][:5]
    return any(_SOURCE_MAP_RE.match(ln) for ln in tail)


__all__ = [
    "HANDED_OFF",
    "MIN_AGREEING_TS_FUNCTIONS",
    "TS_PROFILE_RECIPE",
    "ProfileConversion",
    "accept_source_positions",
    "convert_profile",
    "handed_off_share",
    "installed_module_path",
    "is_child_process_frame",
    "is_import_frame",
    "is_library_frame",
    "is_native_frame",
    "merge_runs",
    "package_name",
    "refuse_compiled_positions",
]
