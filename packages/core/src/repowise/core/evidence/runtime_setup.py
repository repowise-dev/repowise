"""Runtime targets for ``evidence setup``: what to profile in each unit, and how.

A target is a real entry point, a benchmark or the unit-test suite, in that
order: a claim may not exceed its workload class, and only an entry point may
lead (a benchmark speaks through its own results, ``evidence.benchmarks``).
Entry points come from their owners: console scripts from the unit's
``pyproject.toml`` (:func:`~repowise.core.generation.flow_entries.console_scripts`),
the stored entry-point flag ranked by
:func:`~repowise.core.generation.entry_points.rank_entry_point_paths`, Go
``package main`` packages (:func:`~repowise.core.analysis.published_packages.go_main_packages`)
and ``package.json`` ``bin`` files (:func:`~repowise.core.ingestion.always_run.own_code`).
A Python web app's entry file that builds an ASGI app at module level is
served under uvicorn, for the agent to drive with requests; a WSGI app (Flask,
or the app a ``wsgi.py`` builds) is served by gunicorn under ``perf profile``.
Benchmarks are the stored functions :func:`~repowise.core.code_origin.is_benchmark_function`
accepts.

Every recipe needs no elevated privileges: pyinstrument in process for
Python, ``go test -cpuprofile`` for Go, ``node --cpu-prof`` for JavaScript
(a ``bin`` file, or the test runner's own script for the suite). Profiles
land in ``.repowise/``. TypeScript is refused: its positions are in the
compiled JavaScript. A Maven or Gradle unit gets one JVM target the agent
finishes (:func:`_jvm_target`): JDK Flight Recorder through
``JAVA_TOOL_OPTIONS`` on the run it chooses, then ``jfr print``.
"""

from __future__ import annotations

import os
import posixpath
import re
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..analysis.published_packages import go_imports_pprof, go_serves
from ..code_origin import is_benchmark_function
from ..test_runners.stacks import Stack
from .profile_convert import TS_PROFILE_RECIPE

if TYPE_CHECKING:
    from ..build_units.model import BuildUnit, BuildUnitIndex

#: Where recipes write profiles, repo-relative; the index lives here too.
PROFILE_DIR = ".repowise"
EVIDENCE_STATUS_COMMAND = "repowise evidence status"
#: Profiles a command and stores the run in one step.
PERF_PROFILE = "repowise perf profile"
#: Targets of one class shown per unit; the default answer stays small.
PER_CLASS = 3
CLASS_ORDER = ("entry_point", "benchmark", "unit_test")

_TS = (".ts", ".tsx", ".mts", ".cts")
_JS = (".js", ".mjs", ".cjs")
_PYTEST_WORD = re.compile(r"(?<![\w-])pytest(?![\w-])")
#: Origins whose tests and benchmarks are not profiled.
_NOT_OURS = frozenset({"vendored", "generated"})
# Paths and module names reach printed commands; anything a shell could read
# as more than a path (``$``, quotes, ``;``, ``,`` in PowerShell) is left out.
_SAFE_PATH = re.compile(r"(?!-)[\w.+=/-]*")
_MODULE = re.compile(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*")
# The launchers a Python unit's test command may start with; anything else
# (an env assignment, ``cd x &&``, ``coverage run``) runs plain ``python``.
_COMMAND_WORDS = frozenset({"pytest", "python", "py.test"})
_LAUNCHERS = (("uv", "run"), ("poetry", "run"), ("pdm", "run"), ("hatch", "run"), ("pipenv", "run"))

# pyinstrument through its API, sampling every 10 ms (100 Hz, as Go's pprof
# and py-spy do) and written by the recipe as a sampled speedscope profile:
# one sample per pyinstrument sample, weighted by the wall time it covered.
# That keeps the sample count, so every share has an interval, and keeps the
# file small: the renderer's evented output (no sample count) grew to about
# 100 MB for a 10-minute run. A frame is pyinstrument's own identifier
# (``co_name``, file, first line). The path is fixed before the program runs,
# so a ``chdir`` does not move it, and an older profile is removed first. The
# profile is written at exit when the run succeeded: no uncaught exception and
# an outermost exit code in ``{ok}``. Only the program's own exit is judged
# (``try``/``except SystemExit`` around the run, through ``exec`` since ``-c``
# is one line), so a ``sys.exit`` a test catches does not fail the run. A run
# stopped by Ctrl-C still writes what it collected: the interrupt unwinds the
# program, which exits as usual. SIGTERM (what a timeout sends) writes the
# profile in the handler, then ends the process with ``os._exit(143)``, so a
# non-daemon thread or a program that swallows the interrupt cannot keep a
# timed-out run alive. ``W`` writes once and is named so the run's own
# ``except ... as e`` cannot unbind it. ``n`` holds the failed-test count a
# pytest run reports; it lands in the profile as ``testsFailed``. Ceiling: a program that installs its own
# ``sys.excepthook`` hides its crashes, one that installs its own SIGINT or
# SIGTERM handler loses the partial profile, and Windows delivers no SIGTERM
# on a kill. Double quotes outside, single inside: one spelling for sh and
# PowerShell. ``perf profile`` profiles a run too short to rank at 10 ms again
# every 1 ms (:data:`FINE_INTERVAL_S`).
_PYINSTRUMENT = (
    "import sys,os,atexit,signal,json;from pyinstrument import Profiler,__version__ as V;"
    "p=Profiler(interval={interval});"
    "o=os.path.abspath('{out}');os.makedirs(os.path.dirname(o),exist_ok=True);"
    "os.path.exists(o) and os.remove(o);f=[];c=[0];i=[];n=[];F={{}};"
    "sys.excepthook=(lambda h:lambda *a:(f.append(1),h(*a)))(sys.excepthook);"
    # chr(36) is ``$``, which sh and PowerShell expand inside double quotes.
    "w=lambda r:json.dump({{chr(36)+'schema':'https://www.speedscope.app/file-format-schema.json',"
    "'exporter':'pyinstrument@'+V,'profiles':[{{'type':'sampled','name':'python','unit':'seconds',"
    "'startValue':0,'endValue':sum(t for _,t in r),"
    "'samples':[[F.setdefault(x.partition(chr(1))[0],len(F)) for x in k] for k,_ in r],"
    "'weights':[round(t,6) for _,t in r]}}],"
    "'shared':{{'frames':[(lambda a:{{'name':a[0],'file':a[1],'line':int(a[2])}})((x.split(chr(0))+['','0'])[:3]) for x in F]}},"
    "**({{'testsFailed':n[0]}} if n else {{}})}},open(o,'w',encoding='utf-8'),separators=(',',':'));"
    "W=lambda:(lambda r:(i or not f and c[0] in {ok}) and w(r))(p.stop().frame_records);"
    "signal.signal(signal.SIGINT,lambda *a:(i.append(1),signal.default_int_handler(*a)));"
    "signal.signal(signal.SIGTERM,lambda *a:(i.append(1),W(),os._exit(143)));"
    "atexit.register(W);"
    "p.start();exec('try:'+chr(10)+' {run}'+chr(10)+'except SystemExit as e:'+chr(10)+' c[0]=e.code;raise')"
)
#: Exit codes a profiled run may end with and still be stored. pytest's 1 means
#: the suite ran and some tests failed: the profile still measured the whole
#: workload, and the count is recorded. 2 to 5 (interrupted, internal error,
#: usage error, no tests) and any crash are refused, unless the recipe's own
#: Ctrl-C or SIGTERM handler saw the run stopped.
_CLEAN_EXITS = "(None,0)"
#: The recipe's sampling interval, and the finer one for a short run (seconds).
INTERVAL_S = 0.01
FINE_INTERVAL_S = 0.001
_TEST_EXITS = "(None,0,1)"
#: How the Python suite recipe may be cut short. A Windows kill delivers no
#: SIGTERM, so only Ctrl-C is promised everywhere.
SUBSET_NOTE = (
    "A subset of the tests is enough: failing tests are fine, and a run stopped with Ctrl-C "
    "(or SIGTERM, which a timeout sends outside Windows) still writes its profile."
)
#: Stands for an entry point's arguments; a shell refuses to run it as printed.
ARGS_PLACEHOLDER = "<args>"
_ARGS_REASON = (
    f"Replace {ARGS_PLACEHOLDER} with the arguments of a representative run, then run it; "
    "with no arguments the program only prints its usage. Replace it in the ingest line's "
    "workload too, with a short name for those arguments (the subcommand), so runs with "
    "different arguments keep separate histories."
)


#: Classes of a profile that ran the program itself, so it measures an entry
#: point of the same name (``production`` windows and benchmarks do not).
_ENTRY_RUN_CLASSES = frozenset({"entry_point", "load_test"})


@dataclass(frozen=True)
class RuntimeInputs:
    """What the index knows that runtime targets need."""

    #: Production files the index flags as entry points, best first.
    entry_files: tuple[str, ...] = ()
    #: ``(path, function)`` of every stored benchmark function outside vendored and generated code.
    benchmarks: tuple[tuple[str, str], ...] = ()
    #: Stored test files outside vendored and generated code, for the unit-test suite's package.
    test_files: tuple[str, ...] = ()
    #: ``(workload, commit)`` of every stored run, so a workload measured at
    #: HEAD is not asked for again.
    measured: frozenset[tuple[str, str]] = frozenset()
    #: ``(workload, commit)`` of every stored profile of the program (an
    #: ``entry_point`` or ``load_test`` run): only one of these named ``app`` or
    #: ``app build`` is a run of the entry point ``app``, never a benchmark ``app bench``.
    entry_measured: frozenset[tuple[str, str]] = frozenset()
    #: A run of a class that may lead a speed answer (``evidence.hotness.LEAD_CLASSES``:
    #: an entry point, a load test or production) is stored, at any commit.
    leads: bool = False
    #: ``(source, manifest)`` of each error tracker production code reports to,
    #: while no ``error_event`` run is stored (:func:`unconnected_error_reporters`);
    #: ``evidence setup``'s loader reads it, the other callers leave it empty.
    error_reporters: tuple[tuple[str, str], ...] = ()


async def _stored_benchmarks(session: Any, repository_id: str) -> set[tuple[str, str]]:
    """``(path, function)`` of stored benchmark functions the planners profile
    (:func:`is_benchmark_function`): Go ``Benchmark*`` and pytest-benchmark."""
    from sqlalchemy import and_, or_, select

    from ..persistence.models import WikiSymbol

    query = select(WikiSymbol.file_path, WikiSymbol.name).where(
        WikiSymbol.repository_id == repository_id,
        or_(
            and_(WikiSymbol.file_path.like("%_test.go"), WikiSymbol.name.like("Benchmark%")),
            and_(
                WikiSymbol.file_path.like("%.py"),
                # Every benchmark path rule has "bench" in it.
                WikiSymbol.file_path.ilike("%bench%"),
                or_(WikiSymbol.name.like("bench%"), WikiSymbol.name.like("test%")),
            ),
        ),
    )
    rows = await session.execute(query)
    return {(r.file_path, r.name) for r in rows if is_benchmark_function(r.file_path, r.name)}


async def load_runtime_inputs(session: Any, repository_id: str) -> RuntimeInputs:
    """The stored entry points, benchmark functions and test files of a repository."""
    from sqlalchemy import or_, select

    from ..generation.entry_points import rank_entry_point_paths
    from ..persistence.crud import list_evidence_runs
    from ..persistence.models import GraphNode
    from .hotness import LEAD_CLASSES
    from .ingest import load_origins

    files = await session.execute(
        select(GraphNode.node_id, GraphNode.is_entry_point, GraphNode.is_test).where(
            GraphNode.repository_id == repository_id,
            GraphNode.node_type == "file",
            or_(GraphNode.is_entry_point.is_(True), GraphNode.is_test.is_(True)),
        )
    )
    rows = list(files)
    entries = [r.node_id for r in rows if r.is_entry_point]
    tests = [r.node_id for r in rows if r.is_test]
    benchmarks = await _stored_benchmarks(session, repository_id)
    origins = await load_origins(
        session, repository_id, [*entries, *tests, *(p for p, _ in benchmarks)]
    )
    # A copied library's or a generator's tests and benchmarks measure code nobody here maintains.
    ours = {p for p, origin in origins.items() if origin not in _NOT_OURS}
    runs = await list_evidence_runs(session, repository_id)
    return RuntimeInputs(
        entry_files=tuple(
            rank_entry_point_paths(p for p in entries if origins.get(p) == "production")
        ),
        benchmarks=tuple(sorted(b for b in benchmarks if b[0] in ours)),
        test_files=tuple(sorted(p for p in tests if p in ours)),
        measured=frozenset((run.workload_name, run.commit_sha) for run in runs),
        entry_measured=frozenset(
            (run.workload_name, run.commit_sha)
            for run in runs
            if run.kind == "profile" and run.workload_class in _ENTRY_RUN_CLASSES
        ),
        leads=any(run.workload_class in LEAD_CLASSES for run in runs),
    )


#: The evidence kind an error tracker's groups are stored as.
ERROR_KIND = "error_event"


async def error_reporters(session: Any, repository_id: str) -> tuple[tuple[str, str], ...]:
    """``(source, manifest)`` for each error tracker a manifest of production code
    declares a runtime dependency reporting to
    (:func:`~repowise.core.ingestion.external_systems.classifier.error_reporter`), sorted.

    A manifest counts only when its folder holds production code, by the stored
    ``code_origin`` of the files under it: a manifest's own origin says nothing
    (``pom.xml`` and ``Cargo.toml`` are ``build`` files wherever they sit), while
    a test fixture's, an example's or a vendored copy's folder holds no production
    file. A dev dependency, or one in a ``requirements-test.txt`` (any
    :data:`~repowise.core.ingestion.external_systems.pypi.DEV_GROUPS` group), does
    not count either.
    """
    from ..ingestion.external_systems.classifier import error_reporter

    found = await production_dependencies(session, repository_id, error_reporter)
    return tuple(sorted({(source, manifest) for source, _, manifest in found}))


async def production_dependencies(
    session: Any, repository_id: str, label: Callable[[str, str], str | None]
) -> tuple[tuple[str, str, str], ...]:
    """``(label, package, manifest)`` for each stored runtime dependency whose
    registry package ``label(package, ecosystem)`` names, declared by a manifest
    of production code, sorted. The package is the stored ``package`` of an alias
    or rename, else the dependency's ``name``.

    The rules of :func:`error_reporters`, which reads it with
    :func:`~repowise.core.ingestion.external_systems.classifier.error_reporter`.
    """
    from sqlalchemy import select

    from ..persistence.models import ExternalSystem

    rows = await session.execute(
        select(
            ExternalSystem.name,
            ExternalSystem.package,
            ExternalSystem.ecosystem,
            ExternalSystem.declared_in,
        ).where(
            ExternalSystem.repository_id == repository_id,
            ExternalSystem.is_dev_dep.is_(False),
        )
    )
    found: set[tuple[str, str, str]] = set()
    for row in rows:
        # An alias or rename is labelled by the registry package it stands for.
        package = row.package or row.name
        named = label(package, row.ecosystem)
        if named is not None and not _dev_requirements(row.declared_in):
            found.add((named, package, row.declared_in))
    folders = {posixpath.dirname(m) for _, _, m in found}
    # One indexed lookup per folder that declares one: a repository has a handful.
    production = {f for f in folders if await _holds_production_code(session, repository_id, f)}
    return tuple(sorted(f for f in found if posixpath.dirname(f[2]) in production))


def _dev_requirements(manifest: str) -> bool:
    """Whether *manifest* is a ``requirements-<group>.txt`` of a development group."""
    from ..ingestion.external_systems.pypi import DEV_GROUPS, requirements_group

    name = posixpath.basename(manifest)
    return name.startswith("requirements") and requirements_group(name) in DEV_GROUPS


async def _holds_production_code(session: Any, repository_id: str, folder: str) -> bool:
    """Whether a stored ``production`` file sits under *folder* (``""``: the repository)."""
    from sqlalchemy import select

    from ..persistence.models import HealthFileMetric

    query = select(HealthFileMetric.file_path).where(
        HealthFileMetric.repository_id == repository_id,
        HealthFileMetric.code_origin == "production",
    )
    if folder:
        escaped = folder.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        query = query.where(HealthFileMetric.file_path.like(f"{escaped}/%", escape="\\"))
    return (await session.execute(query.limit(1))).first() is not None


async def unconnected_error_reporters(
    session: Any, repository_id: str
) -> tuple[tuple[str, str], ...]:
    """:func:`error_reporters` while no ``error_event`` run is stored; empty once one is."""
    if await errors_stored(session, repository_id):
        return ()
    return await error_reporters(session, repository_id)


async def errors_stored(session: Any, repository_id: str) -> bool:
    """Whether any production error run (``error_event``) is stored, from any tracker."""
    from sqlalchemy import select

    from ..persistence.models import EvidenceRun

    stored = await session.execute(
        select(EvidenceRun.id)
        .where(EvidenceRun.repository_id == repository_id, EvidenceRun.kind == ERROR_KIND)
        .limit(1)
    )
    return stored.first() is not None


async def stored_target_classes(session: Any, repository_id: str) -> tuple[str, ...]:
    """Workload classes ``evidence setup`` would plan a profile for, from the
    index alone, in :data:`CLASS_ORDER`.

    Held to what the planners above profile from stored inputs, with the same
    origin rules as :func:`load_runtime_inputs`: a production Python
    ``__main__.py``, a Python or Go test file of our own (only those stacks
    profile a suite), and, when neither exists, a stored benchmark function
    (:func:`_stored_benchmarks`). About 40 ms on an 8,000-file index where
    the full load takes 200 ms. Ceiling: an entry point found only on disk
    (a console script, a ``package.json`` bin) and a stack whose test runner
    detection fails are not read here, so this can say less than setup
    prints; a test file in a unit setup finds no stack for can say more.
    Read only without the checkout: with one, the actions loader reads what
    setup offers (:func:`~.setup.load_runtime_offer`).
    """
    from sqlalchemy import or_, select

    from ..code_origin import path_origin
    from ..persistence.models import GraphNode, HealthFileMetric
    from .ingest import load_origins

    def files(*where: Any) -> Any:
        return (
            select(GraphNode.node_id, HealthFileMetric.code_origin)
            .outerjoin(
                HealthFileMetric,
                (HealthFileMetric.repository_id == GraphNode.repository_id)
                & (HealthFileMetric.file_path == GraphNode.node_id),
            )
            .where(GraphNode.repository_id == repository_id, GraphNode.node_type == "file", *where)
        )

    def origin(row: Any) -> str:
        return row.code_origin or path_origin(row.node_id)

    found: list[str] = []
    mains = files(GraphNode.is_entry_point.is_(True), GraphNode.node_id.like("%/__main__.py"))
    if any(origin(r) == "production" for r in await session.execute(mains)):
        found.append("entry_point")
    suite = (
        GraphNode.is_test.is_(True),
        or_(GraphNode.node_id.like("%.py"), GraphNode.node_id.like("%_test.go")),
    )
    # One test file with a stored origin of ours settles it; only an index
    # without stored origins reads every test file's path.
    stored = files(*suite, HealthFileMetric.code_origin.not_in(_NOT_OURS)).limit(1)
    has_tests = (await session.execute(stored)).first() is not None or any(
        origin(r) not in _NOT_OURS
        for r in await session.execute(files(*suite, HealthFileMetric.code_origin.is_(None)))
    )
    if not found and not has_tests:
        benches = await _stored_benchmarks(session, repository_id)
        origins = await load_origins(session, repository_id, (p for p, _ in benches))
        if any(o not in _NOT_OURS for o in origins.values()):
            found.append("benchmark")
    if has_tests:
        found.append("unit_test")
    return tuple(found)


def _within(root: str, path: str) -> bool:
    return not root or path == root or path.startswith(root + "/")


@dataclass(frozen=True)
class _Owners:
    """Who owns a file: every stack's root, and the stored build units when the index has them."""

    roots: Collection[str]
    units: BuildUnitIndex | None = None


def _owners(roots: Collection[str], units: BuildUnitIndex | None) -> _Owners:
    return _Owners(frozenset(roots), units if units is not None and units.units else None)


def _elsewhere(root: str, owners: _Owners, path: str, dir_language: str | None) -> bool:
    """Whether *path*, under *root*, belongs to another unit (see :func:`_owned`)."""
    held: tuple[BuildUnit, ...] = ()
    if owners.units is not None:
        held = (
            owners.units.units_owning(path)
            if dir_language is None
            else owners.units.units_owning_dir(path, dir_language)
        )
    if held:
        return not any(unit.root == root for unit in held)
    return any(r != root and _within(root, r) and _within(r, path) for r in owners.roots)


def _owned(
    root: str, owners: _Owners, path: str, *, dir_language: str | None = None
) -> str | None:
    """*path* relative to the unit *root*; None outside it, in a deeper unit, or unsafe to print.

    *path* is a file, or with *dir_language* a directory of that language's
    code (a Go ``main`` package). Its unit is the build units' answer
    (:meth:`BuildUnitIndex.units_owning`, :meth:`BuildUnitIndex.units_owning_dir`)
    when they name one: *path* is the stack's when a unit owning it has the
    stack's root. Without stored units, or for a path they do not place, the
    deepest stack root holding it.
    """
    if not _within(root, path) or _elsewhere(root, owners, path, dir_language):
        return None
    if not _SAFE_PATH.fullmatch(path) or ".." in path.split("/"):
        return None
    return path[len(root) + 1 :] if root else path


def _slug(name: str) -> str:
    return re.sub(r"[^\w-]+", "-", name).strip("-") or "run"


def _profile_path(name: str, suffix: str) -> str:
    return f"{PROFILE_DIR}/{_slug(name)}{suffix}"


def _named(root: str, name: str, suffix: str) -> tuple[str, str]:
    """A target's workload name and profile path, both carrying the unit *root*.

    Every target is named here, so two units never share a workload (one's
    run at HEAD would hide the other's) or a profile file.
    """
    workload = f"{root}: {name}" if root else name
    return workload, _profile_path(workload, suffix)


def _readable(input_format: str) -> bool:
    """Whether this build's ``evidence add`` reads *input_format* (the profile-format registry)."""
    from .profile_formats import profile_formats

    try:
        profile_formats.get(input_format)
    except (KeyError, LookupError):
        return False
    return True


def _from(root: str, path: str) -> str:
    """Repo-relative *path* as a command run in the unit *root* names it."""
    return posixpath.relpath(path, root) if root else path


def _fresh(path: str) -> str:
    """A step that removes an older profile at *path*, so a run that fails leaves nothing to ingest.

    git, since evidence needs a checkout anyway, spells it the same in sh and
    PowerShell; ``-x`` reaches the ignored ``.repowise/``.
    """
    return f"git clean -fqx -- {path}"


def evidence_ingest_line(
    profile: str, workload: str, workload_class: str, commit: str, command: str | None = None
) -> str:
    """The ``evidence add`` line for a profile, run from the repository root.

    *command* is the workload's own command line without the profiler, which
    the run stores (``--command``) so its verify line reruns it."""
    stored = f' --command "{command}"' if command else ""
    return (
        f'repowise evidence add {profile} --workload "{workload}"{stored} '
        f"--class {workload_class} --commit {commit}"
    )


#: An entry point's command a verify line may print as typed: inside the
#: ingest line's double quotes, no shell reads it differently.
_PLAIN_COMMAND = re.compile(r"[\w ./:=+-]+")


def _stored_command(workload_class: str, timed: str | None) -> str | None:
    """The command an entry point's ingest line stores: *timed*, the program
    without the profiler (:func:`_rerun`), when every shell reads it as written."""
    if workload_class != "entry_point" or not timed or not _PLAIN_COMMAND.fullmatch(timed):
        return None
    return timed


def _rerun(root: str, command: str) -> str | None:
    """*command*, an entry point's program without the profiler, as its
    ``timed`` field, for a unit at the repository root: ``perf measure`` runs
    it where the verify line is typed. Ceiling: a nested unit's program gets
    none, so its verify keeps the placeholder; storing one needs the unit's
    directory with it."""
    return None if root else command


def _target(
    workload_class: str,
    name: str,
    *,
    cwd: str,
    command: str | None,
    profile: str | None,
    commit: str | None,
    input_format: str | None = None,
    prerequisites: Sequence[str] = (),
    reason: str | None = None,
    timed: str | None = None,
    note: str | None = None,
) -> dict[str, Any]:
    """One runtime target, JSON-ready.

    *timed* is the same workload without the profiler, for ``perf measure``;
    it rides under ``timed`` until :func:`runtime_targets` drops it, as
    *input_format* rides under ``format`` for :func:`offered_targets`.

    ``ingest`` is None when the run cannot be read yet: no commit, or
    *input_format* (what the recipe writes) is not a registered profile
    format in this build. ``next_call`` only takes targets with an ingest
    line and no ``reason``, so a recipe whose output would be refused, or one
    an agent must finish first (an entry point's arguments), never leads the loop.
    """
    ingest = None
    if command and profile and reason is None:
        if input_format is not None and not _readable(input_format):
            reason = f"This build of repowise does not read {input_format} files yet."
        elif commit:
            ingest = evidence_ingest_line(
                profile, name, workload_class, commit, _stored_command(workload_class, timed)
            )
        else:
            reason = "Not a git checkout: evidence needs the commit it measured."
    return {
        "class": workload_class,
        "workload": name,
        "cwd": cwd,
        "prerequisites": list(prerequisites) if command else [],
        "command": command,
        "profile": profile,
        "ingest": ingest,
        "reason": reason,
        **({"timed": timed} if command and timed else {}),
        **({"format": input_format} if ingest and input_format else {}),
        **({"note": note} if command and note else {}),
    }


# ---------------------------------------------------------------------------
# Python
# ---------------------------------------------------------------------------


def _env_prefix(stack: Stack) -> list[str]:
    """The launcher the unit's tests run under (``uv run``, ``poetry run``), or none.

    Read off its coverage command, so a profile runs in the environment its
    tests run in.
    """
    words = stack.test.split()
    if tuple(words[:2]) not in _LAUNCHERS:
        return []
    out, rest = words[:2], words[2:]
    while rest and rest[0].startswith("-"):
        option, rest = rest[0], rest[1:]
        # An option's value is the next word, unless that word starts the command.
        value = (
            []
            if "=" in option or not rest or rest[0].startswith("-") or rest[0] in _COMMAND_WORDS
            else [rest.pop(0)]
        )
        # ``--with pytest-cov`` adds the coverage plugin, which a profile does not need.
        if [option, *value] != ["--with", "pytest-cov"]:
            out += [option, *value]
    return out


def _python_launcher(stack: Stack) -> tuple[str, list[str]]:
    """The ``python`` that runs with pyinstrument in the unit's environment, and its install steps."""
    prefix = _env_prefix(stack)
    if prefix[:2] == ["uv", "run"]:
        return " ".join([*prefix, "--with", "pyinstrument", "python"]), []
    python = " ".join([*prefix, "python"])
    # The unit's own test install (the project and its test dependencies), then the profiler.
    return python, [*stack.requires, f"{python} -m pip install pyinstrument"]


def pyinstrument_code(
    out: str, run: str, ok: str = _CLEAN_EXITS, interval: float = INTERVAL_S
) -> str:
    """The pyinstrument recipe as the code ``python -c`` runs: *run* (Python
    source, one line) under the sampler every *interval* seconds, the profile
    written to *out*."""
    # *run* sits in a single-quoted literal that ``exec`` reads.
    quoted = run.replace("\\", "\\\\").replace("'", "\\'")
    return _PYINSTRUMENT.format(out=out, run=quoted, ok=ok, interval=f"{interval:g}")


def _pyinstrument(launcher: str, out: str, run: str, ok: str = _CLEAN_EXITS) -> str:
    return f'{launcher} -c "{pyinstrument_code(out, run, ok)}"'


def console_script_run(name: str, module: str, function: str | None) -> str:
    """What runs console script *name* (``module:function``) in process, its
    arguments read from ``sys.argv[1:]``."""
    argv = f"sys.argv=['{name}']+sys.argv[1:];"
    if function:
        return f"{argv}from {module} import {function.split('.')[0]};sys.exit({function}())"
    return f"{argv}import runpy;runpy.run_module('{module}',run_name='__main__',alter_sys=True)"


def module_run(module: str) -> str:
    """What runs ``python -m module`` in process, its arguments read from ``sys.argv[1:]``."""
    return (
        f"sys.argv=['{module}']+sys.argv[1:];import runpy;"
        f"runpy.run_module('{module}',run_name='__main__',alter_sys=True)"
    )


def _python_targets(
    stack: Stack, repo_root: Path, inputs: RuntimeInputs, commit: str | None, owners: _Owners
) -> list[dict[str, Any]]:
    from ..generation.flow_entries import console_scripts

    root = stack.root
    cwd = str(repo_root / root) if root else str(repo_root)
    launcher, needs = _python_launcher(stack)
    # The unit's environment without the profiler: what an entry point's rerun runs in.
    plain = " ".join(_env_prefix(stack))
    out: list[dict[str, Any]] = []

    def profiled(
        cls: str, name: str, run: str, extra: Sequence[str] = (), rerun: str | None = None
    ) -> dict[str, Any]:
        workload, profile = _named(root, name, ".speedscope.json")
        suite = cls == "unit_test"
        command = _pyinstrument(
            launcher, _from(root, profile), run, _TEST_EXITS if suite else _CLEAN_EXITS
        )
        return _target(
            cls,
            workload,
            cwd=cwd,
            command=command,
            profile=profile,
            commit=commit,
            input_format="speedscope",
            prerequisites=[*needs, *extra],
            note=SUBSET_NOTE if suite else None,
            timed=_rerun(root, f"{plain} {rerun}".strip()) if rerun else None,
        )

    for name, (module, function) in sorted(console_scripts(repo_root / root).items()):
        out.append(
            profiled("entry_point", name, console_script_run(name, module, function), rerun=name)
        )
    for path in inputs.entry_files:
        rel = _owned(root, owners, path)
        if rel is None or not rel.endswith("/__main__.py"):
            continue
        module = rel.removeprefix("src/").removesuffix("/__main__.py").replace("/", ".")
        if not _MODULE.fullmatch(module):
            continue
        out.append(
            profiled(
                "entry_point",
                f"python -m {module}",
                module_run(module),
                rerun=f"python -m {module}",
            )
        )
    out += _served_apps(stack, repo_root, inputs, commit, owners)
    out = out[:PER_CLASS]

    if _declares_pytest_benchmark(repo_root, root):
        out.append(_pytest_benchmark(stack, repo_root, commit))
    if stack.test:
        # The paths the unit's coverage command runs (``tests/unit`` beside
        # ``tests/integration``), so the profile never collects slower suites,
        # unless the arguments name tests of their own (a directory, a ``.py``
        # file or a node id, not an option's value as in ``--ignore tests/slow``;
        # a file option's value such as ``--cov-config .coveragerc`` is neither):
        # then they pick what runs. The plugin keeps the failed count for the
        # profile (``n``). A nested unit that runs its own tests stays ignored
        # either way: inside the recipe's double quotes only a quote, ``$``, a
        # backtick or a backslash in its name would break the shell. Ceiling: a
        # directory holding one of those is not ignored by the profile.
        paths = [p for p in stack.test_paths if _SAFE_PATH.fullmatch(p)]
        ignores = [f"--ignore={p}" for p in stack.test_ignores if not re.search(r"[\"'$`\\]", p)]
        tests = "(lambda p:os.path.isdir(p) or p.endswith('.py') and os.path.isfile(p))(x.split('::')[0])"
        run = (
            "a=sys.argv[1:];"
            f"import pytest;sys.exit(pytest.main(([] if any({tests} and not (j and a[j-1] in "
            f"{sorted(_VALUE_OPTIONS)!r}) for j,x in enumerate(a)) "
            f"else {paths!r})+{ignores!r}+a,plugins=[type('R',(),"
            "{'pytest_sessionfinish':lambda s,session:n.append(session.testsfailed)})()]))"
        )
        # A launcher outside uv whose installs do not bring pytest installs it here.
        extra = (
            [f"{launcher} -m pip install pytest"]
            if needs and not any(_PYTEST_WORD.search(n) for n in stack.requires)
            else []
        )
        out.append(profiled("unit_test", "python tests", run, extra))
    return out


#: pytest options whose value is the next word: a path after one is that option's, not one to run.
_VALUE_OPTIONS = frozenset(
    {
        "-k",
        "-m",
        "-p",
        "-c",
        "-o",
        "--ignore",
        "--ignore-glob",
        "--deselect",
        "--rootdir",
        "--confcutdir",
        "--basetemp",
        "--cov",
        "--junitxml",
    }
)
#: A module-level ASGI application: ``app = FastAPI(...)`` or ``Starlette(...)``, annotated or not.
_ASGI_APP = re.compile(
    r"(?m)^([A-Za-z_]\w*)\s*(?::[^=\n]+)?=\s*(?:fastapi\.|starlette\.applications\.)?(?:FastAPI|Starlette)\s*\("
)
#: A module-level Flask application: ``app = Flask(...)``, annotated or not.
_FLASK_APP = re.compile(r"(?m)^([A-Za-z_]\w*)\s*(?::[^=\n]+)?=\s*(?:flask\.)?Flask\s*\(")
#: The application a ``wsgi.py`` builds at module level, by the names gunicorn and
#: Django use: Django's ``get_wsgi_application()``, a factory's ``create_app()``.
#: Only a call: ``app = None`` builds nothing to serve.
_WSGI_FILE_APP = re.compile(
    r"(?m)^(app|application)\s*(?::[^=\n]+)?=\s*[A-Za-z_][\w.]*\s*\("
)
_SERVE_REASON = (
    "Send the requests of a representative workload to the server while it runs (your client, a "
    "load tool or the app's own scripts), then stop it with Ctrl-C; an idle server measures only "
    "its startup."
)
#: Seconds a WSGI app is served under ``perf profile`` before it is stopped.
_SERVE_S = 60
_PROFILE_SERVE_REASON = (
    "Send the requests of a representative workload to the server while it runs (your client, a "
    f"load tool or the app's own scripts); it stops after {_SERVE_S} s (or at Ctrl-C) and the "
    "command stores the run itself, as a load test: its rows are checked by sending the same load "
    "again. Without requests the profile holds little but its startup."
)


def _asgi_apps(
    repo_root: Path, root: str, owners: _Owners, entry_files: Sequence[str]
) -> list[tuple[str, str]]:
    """``(module, app)`` for each stored entry file of the unit that builds an ASGI app at module level.

    Read from disk; the entry-point flag already names a web app's ``main.py``,
    ``app.py``, ``server.py`` and ``asgi.py``. Ceiling: an app made by a
    factory function (``create_app()``) or under another framework is not
    found, and the server's own settings (host, port, reload) are uvicorn's
    defaults.
    """
    return _module_apps(repo_root, root, owners, entry_files, lambda rel: _ASGI_APP)


def _wsgi_apps(
    repo_root: Path, root: str, owners: _Owners, entry_files: Sequence[str]
) -> list[tuple[str, str]]:
    """``(module, app)`` for each stored entry file of the unit that builds a WSGI app at module level:
    a Flask app in any entry file, or ``app`` or ``application`` in a ``wsgi.py``.

    Ceiling: a factory only gunicorn's ``module:create_app()`` reaches, with no
    ``wsgi.py`` calling it, is not found; nor is a WSGI framework other than Flask
    outside a ``wsgi.py``. An entry file holding an ASGI app is left to uvicorn.
    """
    return _module_apps(
        repo_root,
        root,
        owners,
        entry_files,
        lambda rel: _WSGI_FILE_APP if posixpath.basename(rel) == "wsgi.py" else _FLASK_APP,
    )


def _module_apps(
    repo_root: Path,
    root: str,
    owners: _Owners,
    entry_files: Sequence[str],
    pattern: Callable[[str], re.Pattern[str]],
) -> list[tuple[str, str]]:
    """``(module, app)`` for each stored entry file of the unit whose module-level
    assignment *pattern* (chosen by the file's unit-relative path) finds."""
    found: list[tuple[str, str]] = []
    for path in entry_files:
        rel = _owned(root, owners, path)
        if rel is None or not rel.endswith(".py") or rel.endswith("/__main__.py"):
            continue
        module = rel.removeprefix("src/").removesuffix(".py").replace("/", ".")
        if not _MODULE.fullmatch(module):
            continue
        try:
            text = (repo_root / path).read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        # Of several apps in one file, the one named ``app`` is the one served.
        if names := pattern(rel).findall(text):
            found.append((module, "app" if "app" in names else names[0]))
    return found[:PER_CLASS]


def _served_apps(
    stack: Stack, repo_root: Path, inputs: RuntimeInputs, commit: str | None, owners: _Owners
) -> list[dict[str, Any]]:
    """Each module-level ASGI app of the unit, served by uvicorn under the profiler.

    uvicorn imports the app by name and serves it until Ctrl-C (or SIGTERM),
    then returns, so the profile is written as for any clean exit. The ingest
    line stands; the reason keeps the target from leading ``next_call``, as an
    entry point waiting for its arguments is kept.
    """
    root = stack.root
    launcher, needs = _python_launcher(stack)
    server = launcher.replace("--with pyinstrument", "--with pyinstrument --with uvicorn")
    install = [f"{launcher} -m pip install uvicorn"] if needs else []
    out: list[dict[str, Any]] = []
    for module, app in _asgi_apps(repo_root, root, owners, inputs.entry_files):
        workload, profile = _named(root, f"serve {module}:{app}", ".speedscope.json")
        run = f"import uvicorn;uvicorn.run('{module}:{app}')"
        target = _target(
            "entry_point",
            workload,
            cwd=str(repo_root / root) if root else str(repo_root),
            command=_pyinstrument(server, _from(root, profile), run),
            profile=profile,
            commit=commit,
            input_format="speedscope",
            prerequisites=[*needs, *install],
        )
        out.append({**target, "reason": target["reason"] or _SERVE_REASON, "serves": True})
    asgi = {module for module, _ in _asgi_apps(repo_root, root, owners, inputs.entry_files)}
    # gunicorn serves on POSIX only, and Windows refuses perf profile --duration.
    wsgi = [] if os.name == "nt" else _wsgi_apps(repo_root, root, owners, inputs.entry_files)
    for module, app in wsgi:
        if module not in asgi:
            out.append(_wsgi_target(stack, repo_root, commit, f"{module}:{app}"))
    return out


def _wsgi_target(stack: Stack, repo_root: Path, commit: str | None, app: str) -> dict[str, Any]:
    """WSGI *app* (``module:name``) served by gunicorn under ``perf profile``,
    stopped after :data:`_SERVE_S` seconds, which stores the run itself as a
    ``load_test``: its rows are checked by sending the load again, not by timing
    a command.

    py-spy samples the server and its workers from outside, so nothing is
    installed in the app's environment but gunicorn, when the unit does not
    declare it. Like an ASGI app it carries a reason (send it requests), so it
    leads ``next_call`` as an entry point waiting for its run, never as a plain
    step. Ceiling: gunicorn serves on POSIX only, with its own defaults
    (127.0.0.1:8000, one sync worker).
    """
    root = stack.root
    # perf profile names the profile's file itself, so the target names none.
    workload, _ = _named(root, f"serve {app}", ".speedscope.json")
    prefix = _env_prefix(stack)
    declared = _declares(repo_root, root, "gunicorn")
    if not declared and prefix[:2] == ["uv", "run"]:
        prefix = [*prefix, "--with", "gunicorn"]
    python = " ".join([*prefix, "python"])
    install = (
        [] if declared or prefix[:2] == ["uv", "run"] else [f"{python} -m pip install gunicorn"]
    )
    server = " ".join([*prefix, "gunicorn", app])
    command = (
        f'{PERF_PROFILE} --duration {_SERVE_S} --profiler py-spy --workload "{workload}" '
        f"-- {server}"
    )
    target = _target(
        "entry_point",
        workload,
        cwd=str(repo_root / root) if root else str(repo_root),
        command=command,
        profile=None,
        commit=commit,
        prerequisites=[*(stack.requires if prefix[:2] != ["uv", "run"] else ()), *install],
        reason=_PROFILE_SERVE_REASON,
    )
    return {**target, "serves": True}


def stores_run(target: Mapping[str, Any]) -> bool:
    """Whether *target*'s command stores its run itself (``perf profile``), with no ingest line."""
    return (target["command"] or "").startswith(PERF_PROFILE)


def _pytest_benchmark(stack: Stack, repo_root: Path, commit: str | None) -> dict[str, Any]:
    """pytest-benchmark over the unit, in the unit's environment.

    Node ids are relative to pytest's rootdir, so this runs from the repository
    root; uv is pointed at the unit's project. Ceiling: a nested unit outside
    uv gets no install steps, since its install lines name paths from its own
    directory.
    """
    root = stack.root
    name, profile = _named(root, "pytest bench", ".json")
    prefix = _env_prefix(stack)
    if root and prefix[:2] == ["uv", "run"]:
        prefix[2:2] = ["--project", root]
    run = [*prefix, "pytest", *([root] if root else []), "--benchmark-only"]
    # Rounds fill a fixed time (``--benchmark-max-time``) whatever one call
    # costs; with none, each benchmark runs its minimum rounds, so wall time
    # follows the change. (``--benchmark-disable`` is refused with ``--benchmark-only``.)
    timed = " ".join([*run, "--benchmark-max-time=0", "--benchmark-min-rounds=10"])
    command = " ".join([*run, f"--benchmark-json={profile}"])
    return _target(
        "benchmark",
        name,
        cwd=str(repo_root),
        command=command,
        profile=profile,
        commit=commit,
        input_format="pytest-benchmark",
        prerequisites=[*(() if root else stack.requires), _fresh(profile)],
        timed=timed,
    )


def _declares_pytest_benchmark(repo_root: Path, root: str) -> bool:
    """Whether a Python manifest at the unit's root declares pytest-benchmark
    (:func:`_declares`).

    Ceiling: a benchmark file alone is not enough, since asv and plain scripts
    use the same names and ``--benchmark-only`` needs the plugin.
    """
    return _declares(repo_root, root, "pytest-benchmark")


def _declares(repo_root: Path, root: str, dist: str) -> bool:
    """Whether a Python manifest at the unit's root declares *dist*,
    as the package layer finds and reads them
    (:func:`~repowise.core.ingestion.external_systems.manifests_in`, the
    pypi reader with PEP 735 groups).

    Read from the checkout, not the stored declarations: those stop four
    directories down, leave out ``[dependency-groups]`` (F-L61-4, an owner
    decision for the registry, unit deps and advisories) and lag a manifest
    edited since the last index.

    Ceiling: a declaration the reader does not parse (a tool's own
    environment table) is not seen.
    """
    from ..analysis.external_systems.pypi_imports import pypi_dist_key
    from ..ingestion.external_systems import manifests_in, pypi

    return any(
        pypi_dist_key(record.name) == dist
        for manifest in manifests_in(repo_root / root, "pypi")
        for record in pypi.parse(manifest, repo_root, dependency_groups=True)
    )


# ---------------------------------------------------------------------------
# Go
# ---------------------------------------------------------------------------


def _go_package_arg(rel_dir: str) -> str:
    return f"./{rel_dir}" if rel_dir else "."


def _go_profiled(root: str, rel_dir: str, flags: str, name: str) -> tuple[str, str, str, str]:
    """The workload, the ``go test`` line profiling one package, its profile
    path, and the same line without the profile (what ``perf measure`` times)."""
    workload, profile = _named(root, name, ".pprof")
    binary = profile.removesuffix(".pprof") + ".test"
    parts = [
        "go test",
        flags,
        "-count=1",
        f"-o {_from(root, binary)}",
        f"-cpuprofile {_from(root, profile)}",
        _go_package_arg(rel_dir),
    ]
    # ``-bench`` runs each benchmark for about a second whatever one call costs, so
    # wall time is timed over a fixed iteration count instead. Ceiling: one count
    # for every benchmark; a per-benchmark count needs its measured cost.
    timed = [
        "go test",
        flags.replace("-bench .", "-bench . -benchtime=10x"),
        "-count=1",
        _go_package_arg(rel_dir),
    ]
    return workload, " ".join(p for p in parts if p), profile, " ".join(p for p in timed if p)


def _go_bench_results(root: str, rel_dir: str, cwd: str, commit: str | None) -> dict[str, Any]:
    """The package's benchmark results as ``go test`` prints them: time, bytes and allocations per op.

    ``go test`` has no flag that writes them to a file, so the line redirects
    its output; ``>`` reads the same in sh and PowerShell, and the converter
    reads the UTF-16 PowerShell 5 writes. A failed build prints no result
    lines, which ingest refuses.
    """
    name, results = _named(root, f"go bench results {_go_package_arg(rel_dir)}", ".txt")
    command = (
        f"go test '-run=^$' -bench . -benchmem -count=1 {_go_package_arg(rel_dir)} "
        f"> {_from(root, results)}"
    )
    return _target(
        "benchmark",
        name,
        cwd=cwd,
        command=command,
        profile=results,
        commit=commit,
        input_format="go-bench",
    )


#: Where the recipe asks a Go program to serve net/http/pprof: the port its docs use.
GO_PPROF_ADDR = "localhost:6060"
#: A pprof CPU profile one recipe run records, in seconds.
GO_PPROF_SECONDS = 120


def _go_run_target(root: str, rel: str, cwd: str, commit: str | None) -> dict[str, Any]:
    """A Go ``main`` package of a unit that serves nothing: no profiler flag, so no command."""
    workload, _ = _named(root, f"go run {_go_package_arg(rel)}", "")
    return _target(
        "entry_point",
        workload,
        cwd=cwd,
        command=None,
        profile=None,
        commit=commit,
        reason="go run takes no profiler flag; profile this program through a benchmark or test.",
    )


def _go_server_target(
    root: str, main_dir: Path, rel: str, cwd: str, commit: str | None
) -> dict[str, Any]:
    """A Go ``main`` package run as it serves, profiled through net/http/pprof: never a step.

    ``go run`` and a built binary take no profiler flag, so the program serves
    pprof (one it lacks is added for the run, behind a build tag so a normal
    build leaves it out) and ``go tool pprof`` records it under load. Like the
    JVM target, the ingest line is in the reason, so the target is shown but
    not offered (no ``ingest``) until the run exists. A program that runs and
    exits is still best profiled through a benchmark or test.
    """
    package = _go_package_arg(rel)
    name, profile = _named(root, f"go run {package}", ".pprof")
    command = (
        f"go tool pprof -proto -seconds {GO_PPROF_SECONDS} -output {_from(root, profile)} "
        f"http://{GO_PPROF_ADDR}/debug/pprof/profile"
    )
    if go_imports_pprof(main_dir):
        serve = (
            f"It imports net/http/pprof: start it with pprof served on {GO_PPROF_ADDR} (or put "
            "the address it uses in the command; on a mux of its own, pprof answers where the "
            "program mounts it)"
        )
    else:
        serve = (
            f"Add a file to {package} for the run, with `//go:build pprof` first so a normal "
            'build leaves it out: `package main`, `import ("net/http"; _ "net/http/pprof")` and '
            f'`func init() {{ go http.ListenAndServe("{GO_PPROF_ADDR}", nil) }}`. Start it with '
            f"`go run -tags pprof {package}`"
        )
    ingest = evidence_ingest_line(profile, name, "load_test", commit) if commit else None
    reason = (
        f"{serve}, drive it with its real requests, and run this command while they run; it "
        f"records {GO_PPROF_SECONDS} s. Then run"
        + (f": {ingest}." if ingest else " evidence add; evidence needs a git checkout for the commit.")
    )
    target = _target(
        "entry_point",
        name,
        cwd=cwd,
        command=command,
        profile=profile,
        commit=commit,
        input_format="pprof",
        # A build that cannot read pprof says so instead.
        reason=reason if _readable("pprof") else None,
    )
    # Takes no arguments: the run it records is the one the agent started.
    return {**target, "serves": True}


def _go_targets(
    stack: Stack,
    repo_root: Path,
    inputs: RuntimeInputs,
    commit: str | None,
    mains: Iterable[str],
    owners: _Owners,
) -> list[dict[str, Any]]:
    # Ceiling: ``go test -o`` and ``-cpuprofile`` need ``.repowise/`` to exist,
    # which it does once the repository is indexed with a local store.
    root = stack.root
    cwd = str(repo_root / root) if root else str(repo_root)
    out: list[dict[str, Any]] = []
    owned = [
        (main, rel)
        for main in mains
        if (rel := "" if main == root else _owned(root, owners, main, dir_language="go")) is not None
    ]
    # A main package serves when its own files start a server; the one main
    # package of a unit also when the unit's code does (miniflux starts it in
    # internal/). Of several, one serving tells nothing about its siblings.
    sole_serves = len(owned) == 1 and go_serves(repo_root / root, recursive=True)
    for main, rel in owned:
        serves = sole_serves or go_serves(repo_root / main, recursive=False)
        out.append(
            _go_server_target(root, repo_root / main, rel, cwd, commit)
            if serves
            else _go_run_target(root, rel, cwd, commit)
        )
    out = out[:PER_CLASS]
    bench_dirs = sorted(
        {
            posixpath.dirname(rel)
            for p, _ in inputs.benchmarks
            if p.endswith("_test.go") and (rel := _owned(root, owners, p)) is not None
        }
    )
    for rel_dir in bench_dirs[:PER_CLASS]:
        # Benchmarks only: no unit test runs inside the profile.
        name, command, profile, timed = _go_profiled(
            root, rel_dir, "'-run=^$' -bench . -benchmem", f"go bench {_go_package_arg(rel_dir)}"
        )
        out.append(
            _target(
                "benchmark",
                name,
                cwd=cwd,
                command=command,
                profile=profile,
                commit=commit,
                input_format="pprof",
                prerequisites=[_fresh(_from(root, profile))],
                timed=timed,
            )
        )
        out.append(_go_bench_results(root, rel_dir, cwd, commit))
    # The package with the most test files runs the most code; depth breaks ties.
    test_counts = Counter(
        posixpath.dirname(rel)
        for p in inputs.test_files
        if p.endswith("_test.go") and (rel := _owned(root, owners, p)) is not None
    )
    test_dirs = sorted(test_counts, key=lambda d: (-test_counts[d], d.count("/") + bool(d), d))
    if test_dirs:
        name, command, profile, _ = _go_profiled(
            root, test_dirs[0], "", f"go test {_go_package_arg(test_dirs[0])}"
        )
        out.append(
            _target(
                "unit_test",
                name,
                cwd=cwd,
                command=command,
                profile=profile,
                commit=commit,
                input_format="pprof",
                prerequisites=[_fresh(_from(root, profile))],
            )
        )
    return out


# ---------------------------------------------------------------------------
# JavaScript
# ---------------------------------------------------------------------------


#: Why a TypeScript program or suite gets no profile.
_TS_REASON = (
    "TypeScript run through a compiler (Vitest, Jest, ts-node) profiles with positions "
    "in the compiler's output. To profile it, " + TS_PROFILE_RECIPE + "."
)
#: Each JavaScript test runner's own script, which ``node`` runs with the profiler flags.
_RUNNER_SCRIPTS = {
    "mocha": "node_modules/mocha/bin/mocha.js",
    "jest": "node_modules/jest/bin/jest.js",
    "vitest": "node_modules/vitest/vitest.mjs",
}


def _node_suite(
    stack: Stack, repo_root: Path, inputs: RuntimeInputs, commit: str | None, owners: _Owners
) -> dict[str, Any] | None:
    """The unit's test suite under ``node --cpu-prof``, from the runner's own command line
    (:attr:`~repowise.core.test_runners.stacks.Stack.suite`); None without one.

    ``node`` runs the runner's script from the unit's ``node_modules``, so the
    profile holds the tests, not the package manager. Worker processes the
    runner forks inherit the flags and write their own profiles into the
    directory, which ``evidence add`` merges. Refused when most of the unit's
    test files are TypeScript. Ceiling: a workspace that hoists the runner to
    the root's ``node_modules`` has no script at the unit's path.
    """
    head, *args = stack.suite.split() or [""]
    script = _RUNNER_SCRIPTS.get(head)
    if script is None:
        return None
    root = stack.root
    cwd = str(repo_root / root) if root else str(repo_root)
    name, profile = _named(root, "node tests", "")
    tests = [
        p
        for p in inputs.test_files
        if _owned(root, owners, p) is not None and p.endswith((*_TS, *_JS))
    ]
    if sum(p.endswith(_TS) for p in tests) * 2 > len(tests):
        return _target(
            "unit_test", name, cwd=cwd, command=None, profile=None, commit=commit, reason=_TS_REASON
        )
    command = " ".join(["node --cpu-prof", f"--cpu-prof-dir={_from(root, profile)}", script, *args])
    return _target(
        "unit_test",
        name,
        cwd=cwd,
        command=command,
        profile=profile,
        commit=commit,
        input_format="cpuprofile",
        prerequisites=[*stack.requires, _fresh(_from(root, profile))],
    )


def _node_targets(
    stack: Stack, repo_root: Path, inputs: RuntimeInputs, commit: str | None, owners: _Owners
) -> list[dict[str, Any]]:
    from ..ingestion.always_run import own_code

    root = stack.root
    cwd = str(repo_root / root) if root else str(repo_root)
    manifest = posixpath.join(root, "package.json") if root else "package.json"

    def read(path: str) -> str | None:
        try:
            return (repo_root / path).read_text(encoding="utf-8", errors="ignore")
        except OSError:
            return None

    out: list[dict[str, Any]] = []
    for path in sorted(own_code([manifest], read).bin_files)[:PER_CLASS]:
        rel = _owned(root, owners, path)
        if rel is None:
            continue
        # A directory, not one file: ``--cpu-prof`` writes each process and
        # worker thread its own profile there (a fixed name would let a child
        # overwrite the parent's), and ``evidence add`` merges the directory
        # into one run. Cleaned first, so an older run's files never join it.
        name, profile = _named(root, f"node {rel}", "")
        if path.endswith(_TS):
            out.append(
                _target(
                    "entry_point",
                    name,
                    cwd=cwd,
                    command=None,
                    profile=None,
                    commit=commit,
                    reason=_TS_REASON,
                )
            )
            continue
        if not path.endswith(_JS):
            continue
        command = f"node --cpu-prof --cpu-prof-dir={_from(root, profile)} {rel}"
        out.append(
            _target(
                "entry_point",
                name,
                cwd=cwd,
                command=command,
                profile=profile,
                commit=commit,
                input_format="cpuprofile",
                # The program imports its dependencies from node_modules, whatever the test runner.
                prerequisites=[*filter(None, [stack.install]), _fresh(_from(root, profile))],
                timed=_rerun(root, f"node {rel}"),
            )
        )
    suite = _node_suite(stack, repo_root, inputs, commit, owners)
    return [*out, suite] if suite else out


# ---------------------------------------------------------------------------
# JVM (Maven, Gradle)
# ---------------------------------------------------------------------------


def _jvm_target(stack: Stack, repo_root: Path, commit: str | None) -> dict[str, Any]:
    """A JVM run under JDK Flight Recorder, for the agent to start: never a step.

    Which JVM to measure is the agent's call: a unit-test run mostly samples
    JUnit and reflection, so a benchmark or the service under load is asked
    for. The recorder goes in through ``JAVA_TOOL_OPTIONS``, which every JVM
    the build starts reads, since a pom's surefire ``argLine`` is often
    pinned. The command prints the recording's CPU samples as text
    ``evidence add`` reads (``jfr``); the ingest line is in the reason, so
    the target is shown but not offered (no ``ingest``) until the run exists.
    Ceiling: a checkout path with a space splits ``JAVA_TOOL_OPTIONS``.
    """
    root = stack.root
    cwd = str(repo_root / root) if root else str(repo_root)
    name, profile = _named(root, "jvm run", ".jfr.txt")
    recording = profile.removesuffix(".txt")
    command = (
        "jfr print --events jdk.ExecutionSample --stack-depth 64 "
        f"{_from(root, recording)} > {_from(root, profile)}"
    )
    options = (
        f"-XX:StartFlightRecording=filename={(repo_root / recording).as_posix()},settings=profile"
    )
    ingest = evidence_ingest_line(profile, name, "load_test", commit) if commit else None
    reason = (
        f"Start the JVM to measure (a benchmark, or the service under load: unit tests mostly "
        f"measure JUnit) with JAVA_TOOL_OPTIONS={options} in its environment: every JVM reads "
        "it, where a pom's surefire argLine is often pinned. Set it for that JVM alone, since a "
        "build tool's own JVM would write the same file when it exits. When the run ends, run this command"
        + (f", then: {ingest}" if ingest else "; evidence needs a git checkout for the commit.")
    )
    target = _target(
        "entry_point",
        name,
        cwd=cwd,
        command=command,
        profile=profile,
        commit=commit,
        input_format="jfr",
        reason=reason,
    )
    # Takes no arguments: the run it converts is the one the agent started.
    return {**target, "serves": True}


# ---------------------------------------------------------------------------
# .NET
# ---------------------------------------------------------------------------

#: What installs ``dotnet-trace``: a .NET global tool, under ``~/.dotnet/tools``.
DOTNET_TRACE_INSTALL = "dotnet tool install --global dotnet-trace"


def dotnet_trace_output(profile: str) -> str:
    """The ``-o`` path ``dotnet-trace collect`` takes for *profile*: it writes the
    trace there and the speedscope export beside it as ``<name>.speedscope.json``."""
    return profile.removesuffix(".speedscope.json") + ".nettrace"


def _dotnet_target(stack: Stack, repo_root: Path, commit: str | None) -> dict[str, Any]:
    """A .NET run under ``dotnet-trace``, for the agent to start: never a step.

    The command attaches to a running process for two minutes, the shape a
    server under load takes; a program that runs and exits is profiled with
    ``perf profile -- dotnet <app>.dll``, which launches it under the same
    tool. ``dotnet run`` and ``dotnet test`` start the program in a child
    process, so the reason says to build and name the dll. Like the JVM
    target, the ingest line is in the reason, so the target is shown but not
    offered (no ``ingest``) until the run exists.
    """
    root = stack.root
    cwd = str(repo_root / root) if root else str(repo_root)
    name, profile = _named(root, "dotnet run", ".speedscope.json")
    command = (
        "dotnet-trace collect -p <pid> --duration 00:00:02:00 --format Speedscope "
        f"-o {_from(root, dotnet_trace_output(profile))}"
    )
    ingest = evidence_ingest_line(profile, name, "load_test", commit) if commit else None
    reason = (
        "Start the program to measure (a server: drive it with its real requests while the "
        "trace runs), then run this command with its process id in place of <pid>; it "
        f"writes {_from(root, profile)} when the two minutes end. Then run"
        + (f": {ingest}." if ingest else " evidence add; evidence needs a git checkout for the commit.")
        + " For a program that runs and exits, build it and run `repowise perf profile -- dotnet "
        "<bin>/<app>.dll <args>` instead, which stores the run itself: dotnet run and dotnet test "
        "start it in a child process the trace would miss."
    )
    target = _target(
        "entry_point",
        name,
        cwd=cwd,
        command=command,
        profile=profile,
        commit=commit,
        input_format="speedscope",
        prerequisites=(DOTNET_TRACE_INSTALL,),
        reason=reason,
    )
    # Takes no arguments: the run it records is the one the agent started.
    return {**target, "serves": True}


def _native_target(stack: Stack, repo_root: Path, commit: str | None) -> dict[str, Any]:
    """A C or C++ run under gperftools, for the agent to start: never a step.

    Which binary to measure is the agent's call: the build is the project's
    own, so no command names it. Like the JVM target, the target is shown
    but not offered (no ``ingest``) until the run exists; the reason carries
    the ``perf profile`` line, which stores the run itself once the binary
    is built.
    """
    root = stack.root
    cwd = str(repo_root / root) if root else str(repo_root)
    name, _ = _named(root, "native run", ".pb.gz")
    return _target(
        "entry_point",
        name,
        cwd=cwd,
        command=None,
        profile=None,
        commit=commit,
        reason=(
            "Build the project first (its build file says how: autotools, CMake or Meson), "
            "then run `repowise perf profile -- <binary> <args>` with the built binary in "
            "place of <binary>: it stores the run itself, so no ingest line is needed."
        ),
    )


def runtime_targets(
    stack: Stack,
    repo_root: Path,
    inputs: RuntimeInputs,
    commit: str | None,
    go_mains: Sequence[str] = (),
    unit_roots: Collection[str] = (),
    units: BuildUnitIndex | None = None,
) -> list[dict[str, Any]]:
    """One unit's runtime targets: entry points, then benchmarks, then the unit-test suite.

    *unit_roots* are every unit's root: a file under a deeper unit is that
    unit's. *units*, the stored build units, place a file first (:func:`_owned`).
    A unit whose root a shell could misread gets none.
    """
    found = _unit_targets(stack, repo_root, inputs, commit, go_mains, _owners(unit_roots, units))
    return [{k: v for k, v in _awaiting_args(t).items() if k not in _INTERNAL} for t in found]


#: Target keys for the callers in this package, never printed. ``serves``: a
#: server driven by requests, or a JVM run the agent starts: no arguments either way.
_INTERNAL = frozenset({"timed", "format", "serves"})


def offered_targets(
    stacks: Sequence[Stack],
    repo_root: Path,
    inputs: RuntimeInputs,
    commit: str | None,
    go_mains: Sequence[str] = (),
    units: BuildUnitIndex | None = None,
) -> list[dict[str, Any]]:
    """Every unit's runtime targets ``evidence setup`` prints an ingest line for.

    The one answer to whether this repository has anything runtime to run:
    the plan lists these targets, ``next`` asks for runtime evidence only
    while there is one, and ``perf check`` names a benchmark target only when
    one is here. Each keeps ``format``, what its command writes. An entry
    point waiting for its arguments counts: the plan names it under
    ``optional``. *units*: see :func:`runtime_targets`.
    """
    owners = _owners({s.root for s in stacks}, units)
    return [
        t
        for stack in stacks
        for t in _unit_targets(stack, repo_root, inputs, commit, go_mains, owners)
        if is_offered(t)
    ]


def is_offered(target: Mapping[str, Any]) -> bool:
    """Whether the plan offers *target*: it prints an ingest line for its run, or its
    command stores the run itself."""
    return bool(target["ingest"]) or stores_run(target)


def _unit_targets(
    stack: Stack,
    repo_root: Path,
    inputs: RuntimeInputs,
    commit: str | None,
    go_mains: Sequence[str],
    owners: _Owners,
) -> list[dict[str, Any]]:
    if not _SAFE_PATH.fullmatch(stack.root):
        return []
    if stack.language == "python":
        found = _python_targets(stack, repo_root, inputs, commit, owners)
    elif stack.language == "go":
        found = _go_targets(stack, repo_root, inputs, commit, go_mains, owners)
    elif stack.language == "node":
        found = _node_targets(stack, repo_root, inputs, commit, owners)
    elif stack.language == "java":
        found = [_jvm_target(stack, repo_root, commit)]
    elif stack.language == "dotnet":
        found = [_dotnet_target(stack, repo_root, commit)]
    elif stack.language in ("c", "cpp"):
        found = [_native_target(stack, repo_root, commit)]
    else:
        found = []
    return sorted(found, key=lambda t: CLASS_ORDER.index(t["class"]))


def _awaiting_args(target: dict[str, Any]) -> dict[str, Any]:
    """An entry point with the arguments left for the agent: run as printed, it measures its usage screen.

    Its ingest line names the workload per arguments (``app <args>``), so an
    ``init`` run and an ``update`` run of one program never share a history,
    and the command it stores (``--command``) takes the same arguments.
    """
    if target["class"] != "entry_point" or not target["command"] or target.get("serves"):
        return target
    ingest, why = target["ingest"], _ARGS_REASON
    if ingest:
        workload = target["workload"]
        ingest = ingest.replace(
            f'--workload "{workload}"', f'--workload "{workload} {ARGS_PLACEHOLDER}"'
        )
        stored = f'--command "{target.get("timed")}"'
        if stored in ingest:
            ingest = ingest.replace(stored, f'{stored[:-1]} {ARGS_PLACEHOLDER}"')
            why = f"{_ARGS_REASON} {_COMMAND_ARGS_REASON}"
    return {
        **target,
        "command": f"{target['command']} {ARGS_PLACEHOLDER}",
        "ingest": ingest,
        "reason": target["reason"] or why,
    }


#: Added to :data:`_ARGS_REASON` when the ingest line stores the command.
_COMMAND_ARGS_REASON = (
    "Replace it in the ingest line's --command too, with the full arguments (single quotes "
    "around one with a space): the verify line reruns that command."
)


#: The workload classes a timing may come from. A unit-test suite runs far more
#: than the change, and an entry point waits for its arguments
#: (``ARGS_PLACEHOLDER``): run without them it times its usage screen. Neither
#: leads ``next_call``, and neither is timed.
TIMED_CLASSES = ("benchmark",)
#: The language family (:func:`~repowise.core.analysis.health.refactoring.language_family.language_family`)
#: each stack with runtime targets builds.
_STACK_FAMILY = {"python": "python", "go": "go", "node": "js"}


def timed_target(
    stacks: Sequence[Stack],
    repo_root: Path,
    inputs: RuntimeInputs,
    path: str,
    go_mains: Sequence[str] = (),
    units: BuildUnitIndex | None = None,
) -> dict[str, Any] | None:
    """The workload ``perf measure`` times for a change to *path*, or None.

    The first benchmark :func:`runtime_targets` lists for the unit of *path*'s
    language that owns its directory, without the profiler:
    ``{workload, class, command, cwd}``, *cwd* repo-relative (``""`` the root).
    The owner is read by directory and language
    (:meth:`BuildUnitIndex.units_owning_dir`, through :func:`_owned`), since
    ``timed_targets`` caches by both; without stored units, or where they place
    nothing, the deepest stack of that language holding it. *units* also place
    the files the targets name (:func:`runtime_targets`).
    """
    from ..analysis.health.refactoring.language_family import language_family
    from ..build_units.model import path_language

    family = language_family(path)
    candidates = [
        s for s in stacks if _STACK_FAMILY.get(s.language) == family and _within(s.root, path)
    ]
    directory, language = posixpath.dirname(path), path_language(path)
    held = _owners({s.root for s in candidates}, units)
    owners = _owners({s.root for s in stacks}, units)
    for stack in (s for s in candidates if not _elsewhere(s.root, held, directory, language)):
        for target in _unit_targets(stack, repo_root, inputs, None, go_mains, owners):
            if target["class"] in TIMED_CLASSES and target.get("timed"):
                cwd = Path(target["cwd"]).relative_to(repo_root).as_posix()
                return {
                    "workload": target["workload"],
                    "class": target["class"],
                    "command": target["timed"],
                    "cwd": "" if cwd == "." else cwd,
                }
    return None


__all__ = [
    "CLASS_ORDER",
    "ERROR_KIND",
    "EVIDENCE_STATUS_COMMAND",
    "PERF_PROFILE",
    "PROFILE_DIR",
    "RuntimeInputs",
    "error_reporters",
    "errors_stored",
    "evidence_ingest_line",
    "is_offered",
    "load_runtime_inputs",
    "offered_targets",
    "production_dependencies",
    "runtime_targets",
    "stored_target_classes",
    "stores_run",
    "timed_target",
    "unconnected_error_reporters",
]
