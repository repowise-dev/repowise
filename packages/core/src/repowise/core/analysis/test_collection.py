"""Collect the evidence :func:`~repowise.core.analysis.test_selection.select_tests` decides from.

One pipeline for every surface that names the tests a change needs: map each
changed file to the tests whose recorded coverage touches its changed lines and
to the tests the dependency graph shows reaching it, note what the index cannot
see, then hand it all to :func:`select_tests` (:func:`select`).

The inputs are plain data a server can build from what it holds: a
:class:`Checkout` (tracked paths, pytest's conftests and configs, a text
reader) and a change set. Git is read only for the files changed since the
index was built.

Ceiling: two reads still go through the repository path, the commit
``state.json`` records (:func:`_indexed_commit`) and the git diff between the
indexed commit and the change's base (:func:`_gap_routes`). A server without a
checkout passes *indexed_commit* and gets "cannot tell what changed since the
index was built" for the gap, which runs everything; taking the state commit
and the gap as inputs is the upgrade.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import itertools
import re
import sys
from collections.abc import Awaitable, Callable, Collection, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, NamedTuple, TypeVar

import structlog

from ..js_test_roots import JS_TEST_CONFIG_NAMES, JsTestRoots, read_js_test_roots
from ..pytest_roots import PytestRoots
from .function_hunks import FileFunctions
from .test_selection import Selection, TestSelectionConfig, is_runnable_test, project_dirs

log = structlog.get_logger(__name__)

# The whole reverse-import closure: a test importing a module that imports the
# changed file runs it too. No depth limit: the walk ends when no node gains a
# new seed, so a cut-off can never drop a test.
_IMPORT_CLOSURE_DEPTH = sys.maxsize

# Threads reading the test files whose names do not decide.
_READERS = 8


@dataclass(frozen=True)
class Checkout:
    """Tracked paths and the pytest files among them, each read once per selection.

    *read* returns a tracked file's text (``None`` when unreadable) and
    *exists* whether a path is present; :func:`read_checkout` answers both from
    disk, a server may answer them from what it stores; *read* is called from
    several threads. *holding*, when given,
    answers which tracked files hold any of some names without reading each
    file here (``None`` when it cannot); without it every source is read.
    """

    tracked: list[str]
    pytest_texts: list[tuple[str, str]]
    roots: PytestRoots
    read: Callable[[str], str | None]
    exists: Callable[[str], bool]
    holding: Callable[[Collection[str]], Collection[str] | None] | None = None

    @functools.cached_property
    def js_test_roots(self) -> JsTestRoots:
        """Where the tracked Vitest and Jest configs collect tests."""
        configs = [p for p in self.tracked if PurePosixPath(p).name in JS_TEST_CONFIG_NAMES]
        with ThreadPoolExecutor(_READERS) as pool:
            texts = pool.map(lambda p: self.read(p) or "", configs)
            return read_js_test_roots(zip(configs, texts, strict=True))

    @functools.cached_property
    def tests(self) -> tuple[list[str], list[str]]:
        """The tracked tests a runner collects, and the files that may be one but cannot be read.

        A name decides where it can. Else the text does, of a file in a test tree or
        one a Vitest or Jest config collects (:mod:`.test_case_text`), and a ``.test``
        file is tcltest's by its content.
        """
        from ..ingestion.traverser import _tcltest_language
        from .test_case_text import collected_by_config, content_decides, holds_test_case

        tests: list[str] = []
        unreadable: list[str] = []
        unsaid: list[str] = []
        for path in self.tracked:
            if is_runnable_test(path, self.roots):
                tests.append(path)
            elif PurePosixPath(path).suffix.lower() == ".test":
                text = self.read(path)
                if text is None:
                    unreadable.append(path)
                elif _tcltest_language(Path(path), text.encode("utf-8")) == "tcl":
                    tests.append(path)
            elif content_decides(path, self.roots) or self.js_test_roots.collects(path):
                unsaid.append(path)

        def is_one(path: str) -> bool:
            if content_decides(path, self.roots):
                return holds_test_case(path, self.read(path) or "", self.roots)
            return collected_by_config(path, self.js_test_roots, self.read)

        # Opening each file is most of the cost on a cold disk, so several at once.
        # One that cannot be read stays a helper, as its name says.
        with ThreadPoolExecutor(_READERS) as pool:
            held = pool.map(is_one, unsaid)
            tests += itertools.compress(unsaid, held)
        return sorted(tests), sorted(unreadable)


def read_checkout(repo_path, head: str | None = None) -> Checkout:
    """Tracked files, their conftests and pytest configs, and pytest's collection roots.

    With *head* (a change's head commit) ``exists`` also counts that commit's
    tree: a change read from another worktree's branch holds files this working
    tree lacks. Ceiling: tracked paths and texts still come from the working
    tree; reading them at *head* too is the upgrade.
    """
    from .. import git_refs
    from ..pytest_roots import PYTEST_CONFIG_NAMES, read_pytest_roots
    from .test_selection import is_code_file, is_scan_source

    root = Path(repo_path)

    def read(path: str) -> str | None:
        try:
            return (root / path).read_text(encoding="utf-8", errors="ignore")
        except OSError:
            return None

    tracked = sorted(git_refs.tracked_paths(str(root)))
    texts = [
        (p, text)
        for p in tracked
        if is_scan_source(p) and (p.endswith("conftest.py") or not is_code_file(p))
        if (text := read(p)) is not None
    ]
    roots = read_pytest_roots((p, t) for p, t in texts if Path(p).name in PYTEST_CONFIG_NAMES)
    at_head: list[frozenset[str]] = []
    tracked_set = frozenset(tracked)
    gone: list[frozenset[str] | None] = []

    def on_disk(path: str) -> bool:
        # A tracked file is present unless git lists it deleted: one git call
        # instead of a stat per named test, thousands on a large suite.
        # Ceiling: a sparse checkout's skipped files count as present.
        if path in tracked_set:
            if not gone:
                gone.append(git_refs.deleted_paths(str(root)))
            if gone[0] is not None:
                return path not in gone[0]
        return (root / path).is_file()

    def exists(path: str) -> bool:
        if on_disk(path):
            return True
        if head is None:
            return False
        if not at_head:  # read once, on the first path the disk lacks
            at_head.append(git_refs.tracked_paths_at(str(root), head))
        return path in at_head[0]

    return Checkout(tracked, texts, roots, read, exists, lambda n: _git_holding(root, n))


# A cold grep of a large checkout takes seconds; past this the full read answers.
_GREP_TIMEOUT_SECONDS = 30


def _git_holding(root: Path, needles: Collection[str]) -> set[str] | None:
    """Tracked files whose bytes hold any of *needles*, ignoring case: one ``git grep``.

    The names go in on stdin (``-f -``), so no argument list grows with them.
    ``None`` when git cannot answer in time, or for a needle that is not plain
    ASCII on one line, whose matches only the Python read reports. Ceiling: a
    name split by bytes that are not UTF-8 matches the lenient read only.
    """
    from .doc_drift.suggest import git_run

    needles = sorted(set(needles))
    if not needles or not all(n.isascii() and n.isprintable() for n in needles):
        return None
    patterns = "".join(f"{n}\n" for n in needles).encode("utf-8")
    ran = git_run(
        root, "grep", "-l", "-z", "-F", "-i", "--no-color", "-f", "-", "--",
        stdin=patterns, timeout=_GREP_TIMEOUT_SECONDS,
    )  # fmt: skip
    # Exit 1 is "no file holds any".
    if ran is None or ran[0] not in (0, 1):
        return None
    return {p for p in ran[1].decode("utf-8", errors="replace").split("\0") if p}


class SelectionCancelledError(Exception):
    """The caller gave up on this selection; whatever it had found is discarded."""


def _never() -> bool:
    return False


def _stop(cancelled: Callable[[], bool]) -> bool:
    if cancelled():
        raise SelectionCancelledError
    return False


class Plan(NamedTuple):
    """Who names each changed doc or asset, the scope each scoped file runs, and its routes.

    *groups* maps a route standing for a whole package (:func:`_package_groups`)
    to the files it is walked from. *project_dirs* are where a file named like
    a module counts as build config (:func:`~.test_selection.project_dirs`).
    """

    namers: dict[str, list[str]]
    scopes: dict
    routes: list[str]
    groups: dict[str, tuple[str, ...]]
    project_dirs: frozenset[str] | None = None


def plan_scopes(
    change, config, checkout: Checkout, cancelled: Callable[[], bool] = _never
) -> Plan:
    """The change's scopes, reading the sources once and only when a file needs its namers.

    *cancelled* is polled between file reads, so an abandoned selection stops
    reading the checkout.
    """
    from ..test_paths import is_test_related_path
    from .fixture_readers import with_data_file_readers, with_fixture_readers
    from .selection_scopes import (
        is_fixture_data,
        is_manifest,
        keeps_full_run,
        needs_namers,
        trigger_scopes,
    )
    from .test_selection import file_namers, is_code_file

    paths = [*change.files, *change.deleted]
    # A file that runs everything anyway makes every namer search moot.
    # The change's own files count: it may add the manifest that makes a root.
    dirs = project_dirs([*checkout.tracked, *change.files])
    blocked = any(keeps_full_run(p, config, dirs) for p in paths)
    asked = [] if blocked else [p for p in paths if needs_namers(p, config, dirs)]
    namers: dict[str, list[str]] = {}
    if asked:
        namers = file_namers(asked, _scan_texts(checkout, asked, cancelled), is_manifest)
        # One classification per file: it walks the path's parts, and the
        # checkout is every tracked file.
        test_code: list[str] = []
        other: list[str] = []
        for p in checkout.tracked:
            if is_code_file(p):
                (test_code if is_test_related_path(p) else other).append(p)
        namers = with_fixture_readers(namers, test_code, other, checkout.read, checkout.holding)
        # A fixture data file runs the test code reading it; one no test code is
        # known to read, or that production code names, keeps its full run.
        if fixtures := [p for p in asked if is_fixture_data(p, config)]:
            readers = with_data_file_readers(
                fixtures, namers, test_code, other, checkout.read, checkout.holding
            )
            namers = {**{f: n for f, n in namers.items() if f not in fixtures}, **readers}
    scopes = trigger_scopes(paths, checkout.tracked, namers, config, dirs)
    if change.head is None:
        scopes.update(_empty_new_files(change.files, checkout))
    added, sibling_groups = _new_file_scopes(change, checkout, scopes, config, dirs)
    scopes.update(added)
    groups = {**_package_groups(scopes, set(paths)), **sibling_groups}
    routes = sorted({r for scope in scopes.values() for r in scope.routes} - set(paths))
    return Plan(namers, scopes, routes, groups, dirs)


def _package_groups(scopes: dict, changed: set[str]) -> dict[str, tuple[str, ...]]:
    """Route each owner-package scope through one ``<package>/`` route, in place of its files.

    The file needs its package's tests, not which module reaches which test:
    one walk seeded with every file in the package finds the same tests as a
    walk per file, at the cost of one. A *changed* file is left out, as from
    every route: it is looked up as itself, by its changed lines. Mutates
    *scopes* to route through it.
    """
    from dataclasses import replace

    groups: dict[str, tuple[str, ...]] = {}
    for path, scope in scopes.items():
        if scope.basis == "owner-package" and scope.reach and not scope.run_all:
            label = f"{scope.root}/"
            groups[label] = tuple(f for f in scope.reach if f not in changed)
            scopes[path] = replace(scope, reach=(label,))
    return groups


#: Empty files whose presence alone still changes what runs: a package and a pytest scope.
_PRESENCE_MATTERS = frozenset({"__init__.py", "conftest.py"})


def _empty_new_files(paths: Collection[str], checkout: Checkout) -> dict[str, Any]:
    """An untracked code file with no content needs no tests: it holds nothing to run.

    Ceiling: only uncommitted work is read here, so a file committed empty
    keeps its rule; reading it at the change's head is the upgrade.
    """
    from .selection_scopes import Scope
    from .test_selection import EMPTY_NEW_FILE, NO_TESTS_NEEDED, is_code_file

    tracked = set(checkout.tracked)
    out: dict[str, Any] = {}
    for path in paths:
        if path in tracked or not is_code_file(path):
            continue
        if PurePosixPath(path).name in _PRESENCE_MATTERS:
            continue
        text = checkout.read(path)
        if text is not None and not text.strip():
            out[path] = Scope(EMPTY_NEW_FILE, NO_TESTS_NEEDED)
    return out


# File stems that name their directory, not themselves: ``pkg/index.ts`` is
# imported as ``pkg``.
_DIRECTORY_STEMS = frozenset({"index", "__init__", "main", "mod", "page", "route", "layout"})
# Code a tool loads by its file name, which no import names: a runner, bundler
# or framework config (``playwright.config.ts``, ``jest.setup.js``,
# ``setupTests.ts``), a dotfile, ``sitecustomize.py``, a Cargo ``build.rs``. A
# new one keeps its rule: it can change any test.
_TOOL_LOADED = re.compile(
    r"\.(config|setup)\.|^setup|^\.|^(sitecustomize|usercustomize)\.py$|^build\.rs$", re.I
)
# A line that loads a module by name: an import-like keyword, or the word
# written as a path or a dotted name (``"./fresh"``, ``plugins.fresh``).
_LOADS = re.compile(r"\b(import|from|require|use|mod|include|load|extends)\b")
# What is left of a block comment's continuation line, or a line comment in a
# language whose marker the mask does not read.
_COMMENT = re.compile(r"\s*(//|/?\*|--)")


def _without_comment(path: str, line: str) -> str:
    """One added *line* of *path* with its comments blanked, columns kept.

    Python is cut at its comment token (a fragment that does not tokenize is
    kept whole); other languages go through the masking :func:`~.fixture_readers.code_text`
    uses, which keeps ``#`` (a lost ``#include`` would select less).
    """
    import io
    import tokenize

    from .security_scan import mask_comments_and_strings, mask_dialect

    if not path.endswith(".py"):
        return mask_comments_and_strings(
            line, strings=False, hash_comments=False, **mask_dialect(path)
        )
    try:
        for token in tokenize.generate_tokens(io.StringIO(line.strip() + "\n").readline):
            if token.type == tokenize.COMMENT:
                stripped = line.strip()
                return stripped[: token.start[1]]
    except (tokenize.TokenError, SyntaxError, ValueError):
        pass
    return line


def _new_file_scopes(
    change, checkout: Checkout, taken: Mapping[str, Any], config, dirs: Collection[str]
) -> tuple[dict[str, Any], dict[str, tuple[str, ...]]]:
    """A :func:`~.selection_scopes.new_file_scope` for each code file the change
    adds that no other scope took, and the sibling routes, as :func:`_package_groups`.

    The unchanged code beside each file is walked as one ``<dir>/*`` route; a
    changed sibling is looked up as itself. Test code is left to the test rules.
    """
    from ..test_paths import is_test_related_path
    from .selection_scopes import new_file_scope
    from .test_selection import full_run_reason, is_code_file

    tracked = set(checkout.tracked)
    new = set(change.added) & set(change.files)
    if change.head is None:  # uncommitted work: an untracked file is new too
        new |= {p for p in change.files if p not in tracked}
    asked = sorted(
        p
        for p in new
        if p not in taken
        and is_code_file(p)
        and not is_test_related_path(p)
        and not _TOOL_LOADED.search(PurePosixPath(p).name)
        and full_run_reason(p, config.full_run_on, dirs) is None
    )
    if not asked:
        return {}, {}
    namers = _changed_namers(asked, change.files)
    wanted = {str(PurePosixPath(p).parent) for p in asked}
    by_dir: dict[str, list[str]] = {}
    for p in checkout.tracked:
        parent = str(PurePosixPath(p).parent)
        if parent in wanted and p not in new and is_code_file(p) and not is_test_related_path(p):
            by_dir.setdefault(parent, []).append(p)
    scopes: dict[str, Any] = {}
    groups: dict[str, tuple[str, ...]] = {}
    for path in asked:
        parent = str(PurePosixPath(path).parent)
        siblings = by_dir.get(parent, [])
        beside = [s for s in siblings if s in change.files]
        if rest := tuple(s for s in siblings if s not in change.files):
            label = f"{parent}/*"
            groups[label] = rest
            beside.append(label)
        scopes[path] = new_file_scope(path, namers.get(path, ()), tuple(beside), len(siblings))
    return scopes, groups


def _changed_namers(new: Collection[str], files: Mapping[str, Any]) -> dict[str, tuple[str, ...]]:
    """``{new file: the changed code loading it}``: its module word in a line the change adds.

    The word is the file's stem, or its directory's name for a stem that
    names the directory (``pkg/index.ts``). It counts outside comments, in a
    line that loads by name (:data:`_LOADS`), or written as a path or
    dotted name (``"./fresh"``, ``plugins.fresh``). A file naming a new file
    that is named in turn stands for it too, so a chain of added modules
    reaches the changed file at its top. Ceiling: a word match can still
    over-claim (a common stem in an unrelated import line), which replaces the
    full run for a file nothing beside it stands for; an import resolved per
    language is the upgrade.
    """
    from .test_selection import is_code_file

    words: dict[str, set[str]] = {}
    for p in new:
        pure = PurePosixPath(p)
        if word := pure.parent.name if pure.stem in _DIRECTORY_STEMS else pure.stem:
            words.setdefault(word, set()).add(p)
    if not words:
        return {}
    alternatives = "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True))
    pattern = re.compile(rf"(?<![\w$])({alternatives})(?![\w$])")
    direct: dict[str, set[str]] = {}
    for path, diff in files.items():
        lines = getattr(diff, "added", None)
        if not lines or not is_code_file(path):
            continue
        for added in lines:
            line = _without_comment(path, added)
            if _COMMENT.match(line):
                continue
            loads = _LOADS.search(line) is not None
            for m in pattern.finditer(line):
                around = line[m.start() - 1 : m.start()] + line[m.end() : m.end() + 1]
                if loads or any(c in "./\\'\"`" for c in around):
                    for target in words[m.group(1)] - {path}:
                        direct.setdefault(target, set()).add(path)
    out: dict[str, tuple[str, ...]] = {}
    for p in new:
        seen: set[str] = set()
        stack = list(direct.get(p, ()))
        while stack:
            namer = stack.pop()
            if namer in seen or namer == p:
                continue
            seen.add(namer)
            stack.extend(direct.get(namer, ()))
        if seen:
            out[p] = tuple(sorted(seen))
    return out


def _scan_texts(
    checkout: Checkout, asked: Collection[str], cancelled: Callable[[], bool]
) -> Iterator[tuple[str, str]]:
    """``(path, text)`` of every scan source, in tracked order, for :func:`file_namers`.

    With ``checkout.holding`` only the code files holding one of the asked
    names are read: a file holding none names nothing, so :func:`file_namers`
    answers the same. Which name each holds is still decided on its text, so
    one name inside another is attributed exactly as a full read would.
    """
    from .test_selection import is_scan_source

    known = dict(checkout.pytest_texts)  # conftests and pytest configs, read already
    names = {PurePosixPath(p).name for p in asked}
    # A ``//go:embed`` glob or directory pattern does not hold the file's name.
    if any(not p.endswith(".go") for p in asked):
        names.add("go:embed")
    held = checkout.holding(names) if checkout.holding else None
    for p in checkout.tracked:
        if not is_scan_source(p) or _stop(cancelled):
            continue
        if p in known:
            yield p, known[p]
        elif held is None or p in held:
            yield p, checkout.read(p) or ""


async def collect(
    session,
    repo_id: str,
    repo_path,
    change,
    roots: PytestRoots | None = None,
    config: TestSelectionConfig | None = None,
    explain: str | None = None,
    scope_routes: list[str] | tuple[str, ...] = (),
    pytest_texts: dict | None = None,
    *,
    indexed_commit: str | None = None,
    read_source: Callable[[str], str | None] | None = None,
    scope_groups: Mapping[str, Sequence[str]] | None = None,
    cancelled: Callable[[], bool] = _never,
    project_dirs: Collection[str] | None = None,
    known_tests: Collection[str],
) -> dict:
    """Resolve the change's files to impacted tests + labelled fallbacks.

    *indexed_commit* is the index's repository row commit. With a selection
    *config*, files changed since the index was built are walked too, so
    selection can add the tests reaching them; so are *scope_routes*, the
    files a scope runs the tests of (:func:`plan_scopes`). With *explain*, the
    import route from that test to a changed file is looked up as well.
    *pytest_texts* are the checkout's conftests and pytest configs by path;
    without them no conftest route is narrowed. *read_source* (``Checkout.read``)
    lets that narrowing read the modules a conftest takes names from.
    *scope_groups* (``Plan.groups``) names the scope routes standing for a
    set of files. *project_dirs* (``Plan.project_dirs``) tell a changed
    ``setup.py`` module from a build file; without them the name decides.
    *known_tests* (``Checkout.tests``) adds the tests only their text shows to
    those the names show.
    """
    from ..persistence.crud import get_test_coverage_summary
    from ..persistence.crud.analysis.coverage_map import map_is_truncated
    from ..persistence.crud.analysis.health.metrics import health_file_paths
    from ..test_paths import is_test_related_path
    from .function_hunks import function_scoped_lines

    out = empty_result(len(change.files) + len(change.deleted))
    if not out["changed_files"]:
        return out
    _indexed_commit(repo_path, indexed_commit, out)
    known = frozenset(known_tests)

    def is_test(path: str) -> bool:
        return is_runnable_test(path, roots) or path in known

    summary = await get_test_coverage_summary(session, repo_id)
    out["map_empty"] = summary.get("pair_count", 0) == 0
    out["map_truncated"] = map_is_truncated(summary)
    out["measured_commit"] = measured = summary.get("ingested_commit_sha")
    out["map_current"] = out["map_empty"] or measured in {change.base, change.head} - {None}

    # Repo file keys back the filename-pattern fallback (same source the
    # aggregate coverage ingest resolves against).
    repo_keys = await health_file_paths(session, repo_id)
    # git runs off the event loop: a server shares it with other requests.
    routes = (
        []
        if config is None
        else await _gap_routes(
            session, repo_id, repo_path, change, config, repo_keys, out, project_dirs, scope_routes
        )
    )
    routes = sorted({*routes, *scope_routes})
    # git runs off the event loop when the map's commit needs moving to the base.
    out["query_lines"] = lines = await asyncio.to_thread(query_lines, change, measured, repo_path)
    usable = out["map_current"] and not (out["map_empty"] or out["map_truncated"])
    functions = (
        await function_scoped_lines(
            session, repo_id, repo_path, change, measured_side(change, measured), lines
        )
        if usable
        else {}
    )
    modules = (
        await _module_scoped(
            session,
            repo_id,
            repo_path,
            change,
            lines,
            functions,
            repo_keys,
            read_source,
            is_test,
            # By name alone: a test only its text shows may be another's helper too.
            is_support=lambda p: is_test_related_path(p) and not is_runnable_test(p, roots),
        )
        if usable
        else {}
    )
    await resolve_impacted(
        session,
        repo_id,
        lines,
        repo_keys,
        out,
        roots,
        routes,
        pytest_texts,
        read_source=read_source,
        groups=scope_groups,
        cancelled=cancelled,
        functions=functions,
        modules=modules,
    )
    if out["measured_test_files"]:
        # What these read is source text, not code they run: the map cannot speak for them.
        walkers = await _tree_walking_helper_tests(
            session, repo_id, repo_path, read_source, is_test
        )
        out["measured_test_files"] = [t for t in out["measured_test_files"] if t not in walkers]
    _pick_changed_tests(change, known, out)
    # Changed files with lines whose covering tests were matched by file all the same.
    covered = {f for row in out["covered"].values() for f in row["source_files"]}
    out["matched_by_file"] = sorted(
        p
        for p, diff in change.files.items()
        if diff.hunks and lines[p] is None and p in covered
    )
    await _place_tests(session, repo_id, out)
    if explain:
        await _explain_route(session, repo_id, explain, change, out)
    return out


def _pick_changed_tests(change, known_tests: Collection[str], out: dict) -> None:
    """Each changed test is its own pick, one the index has not seen included."""
    mine = dict.fromkeys(p for p in change.files if p in known_tests)
    picked = {r["source_file"] for r in out["inferred"] if r["test_file"] == r["source_file"]}
    out["inferred"] += [
        {"source_file": p, "test_file": p, "via": "changed-test"} for p in mine if p not in picked
    ]
    out["unknown"] = [p for p in out["unknown"] if p not in mine]


async def _module_scoped(
    session,
    repo_id,
    repo_path,
    change,
    lines,
    functions,
    repo_keys,
    read_source,
    is_test,
    *,
    is_support,
) -> dict[str, frozenset[str]]:
    """The changed Python files with module-level changes the per-test map can answer
    (:func:`~.module_hunks.module_scoped_tests`), with the test files each needs."""
    from .function_hunks import is_python_source
    from .module_hunks import module_scoped_tests

    paths = [
        p
        for p, asked in lines.items()
        if asked is not None and p in change.files and p not in functions and is_python_source(p)
    ]
    return await module_scoped_tests(
        session,
        repo_id,
        repo_path,
        change,
        paths,
        repo_keys=repo_keys,
        read_source=read_source,
        is_test=is_test,
        is_support=is_support,
    )


async def _tree_walking_helper_tests(
    session, repo_id: str, repo_path, read_source, is_test: Callable[[str], bool]
) -> set[str]:
    """Test files importing a test helper that lists and reads files under a source
    directory, directly or through other helpers.

    A test doing the walk itself always runs (``always_run``); one calling a
    helper that does is not seen there. The per-test map cannot leave it out
    either: a module-level edit changes the text it reads without it running
    any changed line.
    """
    from ..ingestion.always_run import walks_source_tree
    from .test_reach.db import cached_file_paths, imported_names
    from .test_selection import is_test_helper

    def read(path: str) -> str | None:
        if read_source is not None:
            return read_source(path)
        try:
            return (Path(repo_path) / path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None

    helpers = sorted(p for p in await cached_file_paths(session, repo_id) if is_test_helper(p))
    frontier = [p for p in helpers if (text := read(p)) and walks_source_tree(p, text)]
    seen, tests = set(frontier), set()
    while frontier:
        rows = await imported_names(session, repo_id, frontier)
        frontier = []
        for source, _, _ in rows:
            if is_test(source):
                tests.add(source)
            if is_test_helper(source) and source not in seen:
                seen.add(source)
                frontier.append(source)
    return tests


async def _explain_route(session, repo_id: str, test: str, change, out: dict) -> None:
    """The dependency route from *test* to a changed file, for ``--explain`` only."""
    from .test_reachability import dependency_path

    changed = [*change.files, *change.deleted]
    try:
        out["explain_route"] = await dependency_path(
            session, repo_id, test.split("::", 1)[0], changed
        )
    except Exception as exc:  # the explanation still stands without its route
        log.debug("explain_route_failed", test=test, error=str(exc))
        out["explain_route"] = []


async def _place_tests(session, repo_id: str, out: dict) -> None:
    """Record the tests the graph can see into, and those the indexer found it cannot."""
    from .test_reachability import cached_placement

    if out["graph_error"] is not None:
        return
    try:
        placed, out["always_run_tests"], unscanned_all = await cached_placement(session, repo_id)
        out["placed_tests"] = set(placed)
        unscanned = sorted(unscanned_all & placed)
    except Exception as exc:
        out["graph_error"] = f"{type(exc).__name__}: {exc}"
        return
    # An index older than the check cannot say which tests reach past their
    # imports, so it is out of date like any other; unplaced tests run anyway.
    if unscanned and out["index_problem"] is None:
        out["index_problem"] = (
            f"The index has not checked {len(unscanned)} test file(s) for reaching code "
            f"outside their imports (e.g. {unscanned[0]}); run `repowise update`."
        )


def _indexed_commit(repo_path, row_commit: str | None, out: dict) -> None:
    """The commit the index describes, read by the one resolver the server's freshness uses."""
    from ..workspace.state import resolve_indexed_commit

    resolved = resolve_indexed_commit(Path(repo_path), row_commit)
    if resolved.problem:
        out["index_problem"] = resolved.problem
    out["indexed_commit"] = resolved.sha


async def _gap_routes(
    session,
    repo_id: str,
    repo_path,
    change,
    config,
    repo_keys: set[str],
    out: dict,
    project_dirs: Collection[str] | None,
    scope_routes: Collection[str],
) -> list[str]:
    """Record the files changed since the indexed commit, and return those to walk.

    Only files whose edges may have moved, and whose new edges may lead to
    the change or a scope route (:func:`~.test_selection.split_rewired`), are
    walked. When the graph cannot be read to tell, every such file is.
    """
    from .test_reach.db import (
        cached_call_importers,
        cached_file_paths,
        cached_import_graphs,
        cached_test_files,
    )
    from .test_selection import is_code_file, split_rewired, with_rewired

    try:
        indexed: frozenset[str] | None = await cached_file_paths(session, repo_id)
    except Exception as exc:  # unsplit: every rewired file is walked
        log.debug("gap_split_skipped", error=str(exc))
        indexed = None
    # git and parsing run off the event loop: a server shares it with other requests.
    found = await asyncio.to_thread(
        _rewired_gap, repo_path, change, config, indexed, out, project_dirs
    )
    if found is None:
        return []
    plan, rewired, rewirings, added = found
    unreached: list[str] = []
    if indexed is not None and any(r is not None for r in rewirings.values()):
        try:
            imports = (await cached_import_graphs(session, repo_id))[1]
            calls = await cached_call_importers(session, repo_id)
            # The walks' own leaves: runnable code tests (``_loading_tests`` passes
            # through any other file the index marks a test).
            tests = {
                t
                for t in await cached_test_files(session, repo_id)
                if is_code_file(t) and is_runnable_test(t, is_test=True)
            }
            seeds = [*change.files, *change.deleted, *scope_routes]
            rewired, unreached = split_rewired(
                plan, rewired, rewirings, (imports.importers, calls.importers), seeds, indexed, tests, added
            )
        except Exception as exc:  # unsplit: every rewired file is walked
            log.debug("gap_split_skipped", error=str(exc))
    plan = with_rewired(plan, rewired, repo_keys, unreached)
    out["gap"] = plan
    return list(plan.targets)


def _rewired_gap(
    repo_path,
    change,
    config,
    indexed: Collection[str] | None,
    out: dict,
    project_dirs: Collection[str] | None,
) -> tuple[Any, list[str], dict[str, Any], set[str]] | None:
    """The gap's plan, the candidates whose edges may have moved, what each may
    newly reach (:func:`~.import_drift.rewiring`), and the files added since the
    index; ``None`` when the gap is unknown.

    Each candidate is read at the indexed commit and at the base in one batch
    and compared. New imports resolve against the files the base holds: the
    indexed ones, less those deleted since, plus those added since. Without
    *indexed*, or when that cannot be told, no rewiring is worked out.
    """
    from .change_health.sources import read_blobs
    from .changed_lines import index_gap
    from .import_drift import edges_may_differ
    from .test_selection import plan_gap

    out["index_gap"] = gap = index_gap(str(repo_path), out["indexed_commit"], change)
    if gap is None:
        return None
    plan = plan_gap(gap, config, [*change.files, *change.deleted], project_dirs)
    if not plan.candidates:
        return plan, [], {}, set()
    old, new = out["indexed_commit"], change.base
    # ``rev:./path`` reads from the checkout, which can sit below the git
    # top level; plain ``rev:path`` would miss and read as absent.
    specs = [(rev, f"./{p}") for p in plan.candidates for rev in (old, new)]
    blobs = read_blobs(str(repo_path), specs)
    # Unreadable means nothing was compared, so every candidate may have moved.
    unread = _unread(repo_path, specs, blobs)
    rewired = [
        p
        for p in plan.candidates
        if blobs is None
        or f"./{p}" in unread
        or edges_may_differ(p, blobs.get((old, f"./{p}")), blobs.get((new, f"./{p}")))
    ]
    if blobs is None or not rewired or not indexed:
        return plan, rewired, {}, set()
    readable = [p for p in rewired if f"./{p}" not in unread]
    pairs = {p: (blobs.get((old, f"./{p}")), blobs.get((new, f"./{p}"))) for p in readable}
    try:
        rewirings, added = _rewirings(repo_path, new, gap, indexed, pairs)
    except Exception as exc:  # unsplit: every rewired file is walked
        log.debug("gap_rewiring_failed", error=str(exc))
        return plan, rewired, {}, set()
    return plan, rewired, rewirings, added


def _rewirings(
    repo_path, base: str, gap: Collection[str], indexed: Collection[str], pairs: Mapping
) -> tuple[dict[str, Any], set[str]]:
    """:func:`~.import_drift.rewiring` for each ``{path: (indexed text, base text)}``
    and for each code file added since the index (read whole), and the files
    added since (code only); none when git cannot list the base."""
    from .change_health.sources import read_blobs
    from .import_drift import import_resolver, may_carry_edges, rewiring

    listed = sorted(gap)
    flags = _are_blobs(repo_path, [(base, f"./{p}") for p in listed])
    if flags is None:
        return {}, set()
    present = {p for p, is_blob in zip(listed, flags, strict=True) if is_blob}
    # Data and prose added since import nothing, so they lead nowhere.
    added = {p for p in present - set(indexed) if may_carry_edges(p)}
    resolve = import_resolver(repo_path, (set(indexed) - set(gap)) | present)
    code = sorted(added)
    blobs = read_blobs(str(repo_path), [(base, f"./{p}") for p in code]) or {}
    pairs = {**pairs, **{p: (b"", blobs.get((base, f"./{p}"))) for p in code}}
    return {
        p: rewiring(p, before, after, resolve, frozenset(added))
        for p, (before, after) in pairs.items()
    }, added


def _unread(repo_path, specs: list[tuple[str, str]], blobs: Mapping | None) -> set[str]:
    """Paths a blob read left out although the file exists at that revision.

    A read that stops early (an unparseable header) drops the rest, which
    would read as "added" or "deleted", i.e. unmoved. One batch existence check
    over the missing specs tells those apart from files really absent there;
    when it cannot answer, every missing path counts as unread.
    """
    if blobs is None:
        return set()
    missing = [spec for spec in specs if spec not in blobs]
    if not missing:
        return set()
    flags = _are_blobs(repo_path, missing)
    if flags is None:
        return {path for _, path in missing}
    return {path for (_, path), is_blob in zip(missing, flags, strict=True) if is_blob}


def _are_blobs(repo_path, specs: list[tuple[str, str]]) -> list[bool] | None:
    """Whether each ``(rev, path)`` is a file, in one batch; ``None`` when git cannot say."""
    from .doc_drift.suggest import git_run

    if not specs:
        return []
    request = "".join(f"{rev}:{path}\n" for rev, path in specs).encode("utf-8")
    ran = git_run(Path(repo_path), "cat-file", "--batch-check=%(objecttype)", stdin=request)
    lines = ran[1].decode("utf-8", "replace").splitlines() if ran and ran[0] == 0 else []
    if len(lines) != len(specs):
        return None
    # A missing object echoes the spec back with " missing"; anything else exists.
    return [line == "blob" for line in lines]


def query_lines(
    change, measured: str | None, repo_path=None, *, both_sides: bool = True
) -> dict[str, set[int] | None]:
    """The lines to look up per file, in the line numbers of the commit the map was measured at.

    Coverage measured at the change's base is keyed in the old file's line
    numbers, at its head in the new file's. Measured at an ancestor of the
    base, the base-side lines move back to that commit through one
    ``git diff`` of the changed files (with *repo_path*); a file with a
    touched line in, or right beside, code edited between the two is matched
    by file. Measured anywhere else, or for a deleted or hunkless file, only
    the file can be matched (``None``).

    A pure insertion has no old line: it counts as the lines on both sides of
    it, or with *both_sides* off only as the line before, so code added
    between two functions does not touch the second.
    """
    side = measured_side(change, measured)
    since = None if side else _diffs_since(repo_path, change, measured)
    lines: dict[str, set[int] | None] = dict.fromkeys(change.deleted)
    for path, diff in change.files.items():
        if not diff.hunks:
            lines[path] = None
        elif side:
            lines[path] = _touched_lines(diff.hunks, side, both_sides)
        elif since is not None:
            moved = since.get(path)
            lines[path] = _moved_back(
                moved.hunks if moved else (), _touched_lines(diff.hunks, "old", both_sides)
            )
        else:
            lines[path] = None
    return lines


def indexed_lines(change, indexed_commit: str | None, repo_path=None) -> dict[str, set[int]]:
    """The lines *change* edits per file, numbered as the symbol index has them.

    Code added right after a line counts as that line, so a function added
    straight below another still names the one above. A file keeps its new-side
    numbers when the index read it from the working tree, or when its lines
    cannot be moved back (edited since the index in the same place, an index on
    another branch). Never raises.
    """
    from ..workspace.state import read_repo_state

    try:
        moved = query_lines(change, indexed_commit, repo_path, both_sides=False)
        state = read_repo_state(Path(repo_path)) if repo_path else {}
        uncommitted = {*change.added, *(state.get("working_tree_paths") or ())}
    except Exception as exc:  # what reads the lines stands without the move
        log.debug("indexed_lines_failed", error=f"{type(exc).__name__}: {exc}")
        moved, uncommitted = {}, set()
    lines = {
        path: diff.new_lines if path in uncommitted or moved.get(path) is None else moved[path]
        for path, diff in change.files.items()
    }
    return {path: touched for path, touched in lines.items() if touched}


def _diffs_since(repo_path, change, measured: str | None) -> dict | None:
    """The changed files' diffs from *measured* to the change's base, when it is an ancestor.

    ``None`` when there is no checkout, the map's commit is not an ancestor
    of the base (or not in the clone), or git fails: then every file is
    matched by file.
    """
    import subprocess

    from ..git_refs import is_ancestor
    from .changed_lines import diff_since

    base = change.base
    paths = sorted(p for p, diff in change.files.items() if diff.hunks)
    if repo_path is None or not (measured and base and paths):
        return None
    if not is_ancestor(str(repo_path), measured, base):
        return None
    try:
        return diff_since(str(repo_path), measured, base, paths)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        # A path list too long for one command line lands here too: by file.
        log.debug("map_line_move_failed", error=str(exc))
        return None


def _moved_back(hunks, lines: set[int]) -> set[int] | None:
    """*lines* on the new side of a diff with these *hunks*, at their old-side numbers.

    ``None`` when a line sits in code the diff added or rewrote, or beside
    code it removed: the old side has no one line it was, so the file is
    matched whole.
    """
    from .changed_lines import map_old_line

    for _, _, new_start, new_count in hunks:
        edited = (
            range(new_start, new_start + new_count) if new_count else (new_start, new_start + 1)
        )
        if any(line in edited for line in lines):
            return None
    # The diff read backwards: its new side is the old one.
    back = [(n, nc, o, oc) for o, oc, n, nc in hunks]
    return {map_old_line(back, line) for line in lines}


def measured_side(change, measured: str | None) -> str | None:
    """``"new"`` when the map was measured at the change's head, ``"old"`` at its base."""
    if measured and measured == change.head:
        return "new"
    if measured and measured == change.base:
        return "old"
    return None


def _touched_lines(hunks, side: str, both_sides: bool = True) -> set[int]:
    """Lines the hunks touch on *side*; for a pure insertion or deletion, its two
    neighbours, or only the one before it with *both_sides* off."""
    lines: set[int] = set()
    for old_start, old_count, new_start, new_count in hunks:
        start, count = (old_start, old_count) if side == "old" else (new_start, new_count)
        lines.update(range(start, start + count) if count else {start, start + both_sides} - {0})
    return lines


def empty_result(changed_files: int) -> dict:
    return {
        "no_index": False,
        "map_empty": False,
        "map_current": True,
        "map_truncated": False,
        "measured_commit": None,
        # changed file -> the lines its per-test map lookup asks for (``query_lines``);
        # the changed files with lines whose covering tests are matched by file
        "query_lines": {},
        "matched_by_file": [],
        "indexed_commit": None,
        "index_problem": None,
        "index_gap": None,
        "gap": None,
        "graph_error": None,
        "placed_tests": None,
        "always_run_tests": {},
        "explain_route": [],
        "helper_importers": {},
        "conftest_notes": [],
        "test_hops": {},  # test file -> fewest hops from the change, for ordering only
        "changed_files": changed_files,
        "covered": {},  # test_id -> {test_file, source_files: [...]}
        # test helper no test imports -> the test code naming it (``helper_readers``)
        "helper_readers": {},
        # changed files whose covering tests answer them (``function_hunks``),
        # and every test file the per-test map measured, read only for those
        "function_covered": [],
        # changed files with module-level changes, and the test files that ran
        # code reading a changed name or import one (``module_hunks``)
        "module_covered": {},
        "measured_test_files": [],
        "inferred": [],  # {source_file, test_file, via}
        "unknown": [],  # source_file (nothing knows of a test for it)
    }


async def resolve_impacted(
    session,
    repo_id: str,
    changed: dict[str, set[int] | None],
    repo_keys: set[str],
    out: dict,
    roots: PytestRoots | None = None,
    routes: tuple[str, ...] | list[str] = (),
    pytest_texts: dict | None = None,
    *,
    read_source: Callable[[str], str | None] | None = None,
    groups: Mapping[str, Sequence[str]] | None = None,
    cancelled: Callable[[], bool] = _never,
    functions: Mapping[str, FileFunctions] | None = None,
    modules: Mapping[str, Collection[str]] | None = None,
) -> dict:
    """Classify each changed file: covered tests, inferred tests, or unknown.

    Mutates and returns *out*. Split from :func:`collect` (which reads the
    map summary and the gap) so the diff -> lines -> tests path is testable against a seeded
    ``test_coverage`` table. A file mapped to ``None`` is matched by file, not
    by line (a deleted file, or a map measured at another commit). Every file
    also asks the graph: coverage records what one run executed, so it adds to
    the graph's answer and never replaces it.

    *routes* (files changed since the index was built) are looked up the same
    way, by file, but only to report the tests reaching them: none is guessed
    from its name or listed as unknown. A route *groups* names stands for its
    files, looked up as one.

    Three tiers, and the output says which one answered for every file, because
    they are not interchangeable:

    ``covered``
        Recorded per-test coverage intersecting the changed *lines*. The only
        tier that knows about lines, and the only one that proves execution.
    ``inferred``
        What the graph names, beside any coverage. A changed test is its own
        candidate (``via="changed-test"``). Then the dependency graph, which
        reports which tier answered: tests whose calls reach the file
        (``via="call-graph"``), and every test that imports it, directly or
        through other modules or other tests (``via="import-graph"``). Both are
        recorded edges, and they find suites whose tests are named for
        behaviour, not for the file. The filename pattern answers only
        when the graph is silent (``via="filename-pattern"``). All are
        file-level and all over-claim; none may be read as coverage.
    ``unknown``
        Nothing said anything. Run the full suite.

    *functions* (:func:`~.function_hunks.function_scoped_lines`) are the
    changed files whose every hunk sits inside function bodies. Each is looked
    up by those functions' whole bodies; one the map has tests for is listed in
    ``function_covered``, with the test files the map measured
    (``measured_test_files``): selection keeps of its graph tests only those
    the map never ran, since a measured test that does not cover the change
    only imports it. One the map has no test for is decided like any other.
    """
    from ..persistence.crud import measured_test_files

    functions = functions or {}
    asked = {**changed, **{p: f.lines for p, f in functions.items()}}
    route_only = [r for r in routes if r not in changed]
    graph_targets = sorted({*changed, *route_only})
    has_rows = await _record_coverage(session, repo_id, asked, route_only, out, groups)
    out["function_covered"] = answered = sorted(p for p in functions if p in has_rows)
    out["module_covered"] = {p: sorted(t) for p, t in sorted((modules or {}).items())}
    if answered or out["module_covered"]:
        out["measured_test_files"] = sorted(await measured_test_files(session, repo_id))
    if not graph_targets:
        return out
    try:
        graph = await _graph_candidates(
            session,
            repo_id,
            graph_targets,
            roots,
            pytest_texts=pytest_texts,
            changed=changed,
            read_source=read_source,
            groups=groups,
            cancelled=cancelled,
        )
    except SelectionCancelledError:
        raise
    except Exception as exc:
        # Nothing the graph said can be trusted; selection runs everything.
        out["graph_error"] = f"{type(exc).__name__}: {exc}"
        graph = GraphCandidates({}, {}, [], {}, {})
    out["helper_importers"] = graph.importers
    out["helper_readers"] = graph.readers
    out["conftest_notes"] = graph.notes
    out["test_hops"] = graph.hops
    _record_inferred(graph_targets, graph.candidates, changed, has_rows, repo_keys, out)
    return out


async def _record_coverage(
    session,
    repo_id: str,
    changed: dict[str, set[int] | None],
    route_only: list[str],
    out: dict,
    groups: Mapping[str, Sequence[str]] | None = None,
) -> set[str]:
    """Fill ``out["covered"]`` from the per-test map; return the files it has rows for.

    A route *groups* names gets its files' rows.
    """
    from ..persistence.crud import tests_covering, tests_covering_files

    covered: dict[str, dict] = out["covered"]
    has_rows: set[str] = set()
    by_file = {f: await tests_covering(session, repo_id, f, lines=ls) for f, ls in changed.items()}
    if route_only and not out.get("map_empty"):
        members = {r: (groups or {}).get(r, (r,)) for r in route_only}
        rows = await tests_covering_files(
            session, repo_id, {f for files in members.values() for f in files}
        )
        by_file.update(
            (r, [row for f in files for row in rows.get(f, ())])
            for r, files in members.items()
            if any(f in rows for f in files)
        )
    for source_file, rows in sorted(by_file.items()):
        for r in rows:
            has_rows.add(source_file)
            entry = covered.setdefault(
                r["test_id"],
                {"test_file": r["test_file"], "source_files": []},
            )
            if source_file not in entry["source_files"]:
                entry["source_files"].append(source_file)
    return has_rows


def _record_inferred(
    graph_targets: list[str],
    candidates: dict[str, list],
    changed: Collection[str],
    has_rows: set[str],
    repo_keys: set[str],
    out: dict,
) -> None:
    """``out["inferred"]`` and ``out["unknown"]``, in target order.

    The filename pattern answers only a changed file nothing else did; a
    route is only looked up to link tests to the change.
    """
    from .test_reachability import tests_matching_by_name

    unanswered = [
        f for f in graph_targets if not candidates.get(f) and f not in has_rows and f in changed
    ]
    # One name index for every file that needs a guess, not one per file.
    guesses = tests_matching_by_name(unanswered, repo_keys, repo_keys) if unanswered else {}
    asked = set(unanswered)
    for source_file in graph_targets:
        found = candidates.get(source_file)
        if found:
            out["inferred"].extend(
                {"source_file": source_file, "test_file": t, "via": via} for t, via in found
            )
        elif source_file in asked:
            if guess := guesses.get(source_file):
                out["inferred"].append(
                    {
                        "source_file": source_file,
                        "test_file": guess.tests[0],
                        "via": "filename-pattern",
                    }
                )
            else:
                out["unknown"].append(source_file)


class GraphCandidates(NamedTuple):
    """What :func:`_graph_candidates` found: per-target picks, importers, notes, hops,
    and the test code naming each helper no test imports."""

    candidates: dict[str, list]
    importers: dict[str, list[str]]
    notes: list[str]
    hops: dict[str, int]
    readers: dict[str, list[str]]


async def _graph_candidates(
    session,
    repo_id: str,
    targets: list[str],
    roots: PytestRoots | None = None,
    *,
    pytest_texts: dict | None = None,
    changed: Collection[str] | None = None,
    read_source: Callable[[str], str | None] | None = None,
    groups: Mapping[str, Sequence[str]] | None = None,
    cancelled: Callable[[], bool] = _never,
    tests_only: bool = False,
    cache_dir: Path | None = None,
) -> GraphCandidates:
    """``{target: [(test file, via), ...]}`` from the graph, each test file's importers, notes.

    Candidates come strongest tier first. The importers map says, for every
    test file the walk met, which test files import it. A conftest reached only
    through its imports stands for the tests it can break
    (:mod:`repowise.core.analysis.conftest_routes`), read from *pytest_texts*
    and *read_source*; the notes say what was decided.

    One walk per tier for every target, not one per file: the seed set
    is what makes it cheap. Uncapped, since a trimmed list would drop tests a
    change needs. The import walk treats a test file as a leaf, so the tests
    importing a candidate (a shared base class, a helper module under
    ``tests/``) are added until nothing new appears. Only code counts as a test
    node: a JSON or golden file the index flags as test material is data, not a
    route. A read failure raises.

    The import edges are read once per index state (:func:`cached_import_graphs`)
    and every walk runs over them in memory; *hops* is each candidate's distance to the
    *changed* files (every target when not given; :func:`_test_hops`). A caller asking
    only which tests each target has passes *tests_only*: their order and route labels
    then mean nothing, and there are no hops and no helper scan, which reads every
    test file. *cache_dir* is handed to :func:`~.conftest_routes.scoped_candidates`.
    """
    from .conftest_routes import scoped_candidates
    from .plugin_loaders import local_module_check
    from .test_reachability import cached_file_paths, cached_import_graphs, cached_test_files
    from .test_selection import is_code_file, plugin_loader

    texts = pytest_texts or {}
    # Plugins are judged against the indexed files and the targets, which hold
    # the files changed since the index. Ceiling: a file the index excludes
    # counts as installed here; selection's helper rule reads the checkout.
    files = {*await cached_file_paths(session, repo_id), *targets} if texts else set()
    indexed_tests = await cached_test_files(session, repo_id)
    test_files = {f for f in indexed_tests if is_code_file(f)}
    graph, wide = await cached_import_graphs(session, repo_id)
    found, entries, calls = await _tier_picks(
        session, repo_id, targets, test_files, roots, graph, wide, groups, cancelled, tests_only
    )
    seeds = {t for picks in found.values() for t in picks}
    parents, parent_entries = await _test_importers(
        session, repo_id, seeds, test_files, graph, cancelled
    )
    _stop(cancelled)
    out, notes = await scoped_candidates(
        session,
        repo_id,
        found,
        entries,
        parents,
        parent_entries,
        test_files,
        texts.get,
        plugin_loader=plugin_loader(texts.items(), files),
        local_plugin=local_module_check(files),
        read_source=read_source,
        cache_dir=cache_dir,
    )
    importers = {test: sorted(found_by) for test, found_by in parents.items()}
    if tests_only:
        return GraphCandidates(out, importers, notes, {}, {})
    sources = targets if changed is None else [t for t in targets if t in changed]
    hops = _test_hops(out, calls, wide.hops(sources), set(sources))
    readers = _unimported_helper_readers(out, importers, indexed_tests, read_source)
    return GraphCandidates(out, importers, notes, hops, readers)


def _unimported_helper_readers(
    candidates: Mapping[str, list],
    importers: Mapping[str, list[str]],
    test_files: Collection[str],
    read_source: Callable[[str], str | None] | None,
) -> dict[str, list[str]]:
    """``{test helper the walk met that no test imports: the test files naming it}``.

    *test_files* are every file the index flags as a test, data included: a case
    list naming the helper is a reader too. Read only when such a helper is met,
    since selection otherwise runs everything for it; without *read_source*
    nothing is read and it still does.
    """
    from .fixture_readers import helper_readers
    from .test_selection import is_test_helper

    if read_source is None:
        return {}
    helpers = {
        t
        for picks in candidates.values()
        for t, _ in picks
        if t in test_files and not importers.get(t) and is_test_helper(t)
    }
    return helper_readers(helpers, test_files, read_source) if helpers else {}


def _test_hops(
    candidates: Mapping[str, list],
    calls: Mapping[str, Mapping[str, Any]],
    imports: Mapping[str, int],
    sources: Collection[str],
) -> dict[str, int]:
    """``{test file: fewest hops from any of *sources*}`` for every candidate the graph measures.

    0 for a changed test, else the fewer of the call walk's hops (*calls*, per
    target) and the file-dependency hops (*imports*, :meth:`ImportGraph.hops`
    from *sources*), so 1 is a direct edge. A scope or gap route is not a
    source. Ordering and the headline count only (``test_selection``'s
    ``IMPORT_CLOSURE_HOPS``): no test is selected or dropped for it. A test neither
    measures (a filename guess, one reached only through a route) is absent.
    """
    best: dict[str, int] = {}
    for target, picks in candidates.items():
        by_call = calls.get(target, {}) if target in sources else {}
        for test, via in picks:
            options = [best.get(test), imports.get(test)]
            if via == "changed-test" and target in sources:
                options.append(0)
            if (d := by_call.get(test)) is not None:
                options.append(d.hops)
            if known := [h for h in options if h is not None]:
                best[test] = min(known)
    return best


def _all_tests(reached) -> tuple[str, ...]:
    """Every test a walk found, not the capped list it reports."""
    return reached.all_tests or tuple(reached.tests)


async def _tier_picks(
    session,
    repo_id: str,
    targets: list[str],
    test_files: set[str],
    roots: PytestRoots | None,
    graph=None,
    wide=None,
    groups: Mapping[str, Sequence[str]] | None = None,
    cancelled: Callable[[], bool] = _never,
    tests_only: bool = False,
) -> tuple[dict[str, dict[str, str]], dict[str, dict], dict[str, Mapping[str, Any]]]:
    """``{target: {test file: via}}``: a changed test itself, then the call and import walks.

    Also ``{target: {test file: the files it was reached through}}`` from the
    import walk, and the call walk's distances per target. *wide* is *graph*
    with the package ``__init__.py`` edges (:meth:`ImportGraph.with_package_inits`):
    a test only its walk finds is a ``package-init`` pick. A target *groups*
    names is walked as one unit from its files. With *tests_only* the plain import
    walk is left out: the wide one finds every test it does, under another label.
    """
    from .test_reachability import tests_reaching_by_tier
    from .test_selection import PACKAGE_INIT_VIA, is_runnable_test

    reaching = await tests_reaching_by_tier(
        session,
        repo_id,
        targets,
        test_files=test_files,
        import_graph=graph,
        groups=groups,
        rank=not tests_only,
    )
    walks = [(reaching, None)]
    imports = [(graph, "import-graph")] + ([(wide, PACKAGE_INIT_VIA)] if wide is not None else [])
    if tests_only:
        imports = imports[-1:]
    for g, via in imports:
        # Each walk can run for seconds on a wide change; an abandoned
        # selection stops between them instead of finishing every tier.
        _stop(cancelled)
        walked = await tests_reaching_by_tier(
            session,
            repo_id,
            targets,
            call_depth=0,
            import_depth=_IMPORT_CLOSURE_DEPTH,
            test_files=test_files,
            import_graph=g,
            groups=groups,
            rank=not tests_only,
        )
        walks.append((walked, via))
    # The widest import walk's routes: a superset of the plain one's.
    entries = {t: dict(r.entries or {}) for t, r in walks[-1][0].items()}
    found: dict[str, dict[str, str]] = {}
    for target in targets:
        picks = found.setdefault(target, {})
        # A test the index has not seen yet (new in this change) is still its own pick.
        if target in test_files or is_runnable_test(target, roots):
            picks[target] = "changed-test"
        for walked, via in walks:
            reached = walked.get(target)
            for t in _all_tests(reached) if reached else ():
                picks.setdefault(t, via or reached.via)
    calls = {t: r.reach for t, r in reaching.items() if r.reach}
    return found, entries, calls


async def _test_importers(
    session,
    repo_id: str,
    seeds: set[str],
    test_files: set[str],
    graph=None,
    cancelled: Callable[[], bool] = _never,
) -> tuple[dict[str, set[str]], dict[str, dict]]:
    """``{test file: test files importing it}``, walked until nothing new appears.

    Also ``{test file: {importer: the files it imports on that route}}``.
    """
    from .test_reachability import tests_reaching_by_tier

    parents: dict[str, set[str]] = {}
    routes: dict[str, dict] = {}
    frontier, seen = set(seeds), set(seeds)
    while frontier:
        _stop(cancelled)
        walked = await tests_reaching_by_tier(
            session,
            repo_id,
            sorted(frontier),
            call_depth=0,
            import_depth=_IMPORT_CLOSURE_DEPTH,
            test_files=test_files,
            import_graph=graph,
            rank=False,
        )
        frontier = set()
        for test, reached in walked.items():
            parents.setdefault(test, set()).update(_all_tests(reached))
            routes.setdefault(test, {}).update(reached.entries or {})
            frontier.update(set(_all_tests(reached)) - seen)
        seen |= frontier
    return parents, routes


def select(change, result: dict, config, checkout: Checkout, plan: Plan) -> Selection:
    """The run-all-or-subset decision over *result* (from :func:`collect`)."""
    from .test_selection import (
        SelectionInput,
        is_documentation,
        plugin_loader,
        select_tests,
    )

    named = {g["test_file"] for g in result["inferred"]}
    named |= {i["test_file"] for i in result["covered"].values() if i["test_file"]}
    tracked = checkout.tracked
    go_test_dirs = {str(Path(p).parent.as_posix()) for p in tracked if p.endswith("_test.go")}
    placed = result["placed_tests"]
    known_tests, unreadable_tests = checkout.tests
    return select_tests(
        SelectionInput(
            changed=change.files,
            deleted=change.deleted,
            tiers=result,
            config=config,
            index_available=not result["no_index"],
            label=change.label,
            map_truncated=result["map_truncated"],
            index_gap=result["index_gap"],
            gap=result["gap"],
            index_problem=result["index_problem"]
            or (
                None
                if tracked and not unreadable_tests
                else (
                    f"Cannot read {unreadable_tests[0]}, so its test status is unknown."
                    if unreadable_tests
                    else "git could not list the checkout's files, so its tests are unknown."
                )
            ),
            graph_error=result["graph_error"],
            missing={f for f in named if not checkout.exists(f)},
            go_test_dirs=go_test_dirs,
            known_tests=known_tests,
            doc_readers={p: n[0] for p, n in plan.namers.items() if is_documentation(p)},
            plugin_loader=plugin_loader(checkout.pytest_texts, tracked),
            unplaced_tests=[] if placed is None else [t for t in known_tests if t not in placed],
            always_run_tests=result["always_run_tests"],
            scopes=plan.scopes,
            project_dirs=plan.project_dirs,
        )
    )


async def select_for_change(
    session,
    repo_id: str,
    repo_path,
    change,
    config: TestSelectionConfig,
    checkout: Checkout,
    *,
    indexed_commit: str | None = None,
    cancelled: Callable[[], bool] = _never,
) -> tuple[dict[str, Any], Selection]:
    """:func:`plan_scopes`, :func:`collect` then :func:`select`: what *change* needs, and why.

    Raises :class:`SelectionCancelledError` once *cancelled* turns true.
    """
    # The namer search reads every source when a doc or asset changed: off the loop.
    plan = await asyncio.to_thread(plan_scopes, change, config, checkout, cancelled)
    _stop(cancelled)
    result = await collect(
        session,
        repo_id,
        repo_path,
        change,
        checkout.roots,
        config,
        None,
        plan.routes,
        dict(checkout.pytest_texts),
        indexed_commit=indexed_commit,
        read_source=checkout.read,
        scope_groups=plan.groups,
        cancelled=cancelled,
        project_dirs=plan.project_dirs,
        known_tests=(await asyncio.to_thread(lambda: checkout.tests))[0],
    )
    result["diff"] = change.label
    _stop(cancelled)
    return result, await asyncio.to_thread(select, change, result, config, checkout, plan)


_Read = TypeVar("_Read")

#: ``session.info`` entry :func:`one_test_lookup` keeps its answers under.
_LOOKUP = "test_scope_lookup"


@dataclass
class _Lookup:
    """What :func:`narrow_scopes` and :func:`read_once` read and answered so far."""

    checkouts: dict[str, Checkout] = field(default_factory=dict)
    narrowed: dict[tuple, list[str]] = field(default_factory=dict)
    reads: dict[tuple, Any] = field(default_factory=dict)


@contextlib.contextmanager
def one_test_lookup(session) -> Iterator[None]:
    """Within the block, :func:`narrow_scopes` answers each target once for every asker,
    and the call edges are read once (:func:`~.test_reach.db.callers_held`).

    For a caller that validates several sets of plans over one graph and one
    checkout; it must write neither inside the block.
    """
    from .test_reach.db import callers_held

    session.info[_LOOKUP] = _Lookup()
    try:
        with callers_held(session):
            yield
    finally:
        session.info.pop(_LOOKUP, None)


async def read_once(session, key: tuple, read: Callable[[], Awaitable[_Read]]) -> _Read:
    """*read*'s answer, kept under *key* inside :func:`one_test_lookup`; read afresh outside.

    Shared by every asker, so none changes it.
    """
    lookup = session.info.get(_LOOKUP)
    if lookup is None:
        return await read()
    if key not in lookup.reads:
        lookup.reads[key] = await read()
    return lookup.reads[key]


async def narrow_scopes(
    session, repo_id: str, reached: Mapping[str, Sequence[str]], test_files: Collection[str]
) -> dict[str, list[str]]:
    """*reached* with each conftest or test package a walk stopped at replaced by its tests.

    For surfaces that walk a few hops and do not select: a conftest reached
    only through its imports stands for the tests the selection narrows it to
    (:mod:`repowise.core.analysis.conftest_routes`, the same graph walk), and
    any other scope for every runnable test under its directory. The walk runs
    only for targets that reached a scope. The conftests and pytest configs
    (nested ones included) come from :func:`read_checkout` of the indexed
    checkout. A target the walk gives nothing for, or a checkout that cannot
    be read, keeps every test under each scope it reached. The tests of a scoped
    target come in no useful order: rank them. Keys may be symbol
    ids (``path::name``); the walk starts at their file. Inside
    :func:`one_test_lookup` a target asked again with the same tests, in any
    order, gets its first answer, unless a read failed for that one.
    """
    from .test_reachability import cached_file_paths
    from .test_selection import scope_kind

    out = {t: list(v) for t, v in reached.items()}
    scoped = {t: v for t, v in out.items() if any(scope_kind(x) for x in v)}
    lookup = session.info.get(_LOOKUP) or _Lookup()
    indexed = frozenset(test_files)
    keys = {t: (repo_id, t, frozenset(v), indexed) for t, v in scoped.items()}
    fresh = {t: v for t, v in scoped.items() if keys[t] not in lookup.narrowed}
    if fresh and _LOOKUP in session.info:
        # A target outside the index can decide which plugins count as local for its
        # whole batch, so such a batch is neither split nor kept.
        files = {t.split("::", 1)[0] for t in scoped}
        try:
            known = files <= await cached_file_paths(session, repo_id)
        except Exception as exc:  # `_narrowed` has the fallback for a failed read
            log.debug("narrow_scopes_paths_failed", error=str(exc))
            known = False
        if not known:
            fresh, lookup = scoped, _Lookup(lookup.checkouts)
    if fresh:
        narrowed, complete = await _narrowed(session, repo_id, fresh, test_files, lookup.checkouts)
        out.update(narrowed)
        if complete:
            lookup.narrowed.update((keys[t], tests) for t, tests in narrowed.items())
    out.update((t, list(lookup.narrowed[keys[t]])) for t in scoped.keys() - fresh.keys())
    return out


async def _narrowed(
    session,
    repo_id: str,
    scoped: Mapping[str, list[str]],
    test_files: Collection[str],
    checkouts: dict[str, Checkout],
) -> tuple[dict[str, list[str]], bool]:
    """:func:`narrow_scopes` for targets that each reached a scope, and whether every read worked."""
    from ..persistence.models import Repository
    from ..repo_config import get_repowise_dir
    from .test_selection import expand_test_scopes, runnable_tests, scope_kind

    local = await session.get(Repository, repo_id)
    texts: dict[str, str] = {}
    read_source = cache_dir = None
    complete = True
    if local is not None and local.local_path and Path(local.local_path).is_dir():
        try:
            checkout = checkouts.get(local.local_path)
            if checkout is None:
                checkout = await asyncio.to_thread(read_checkout, local.local_path)
                checkouts[local.local_path] = checkout
            texts = dict(checkout.pytest_texts)
            read_source = checkout.read
            cache_dir = get_repowise_dir(local.local_path)
        except Exception as exc:  # unread conftests keep every test under them
            log.debug("narrow_scopes_checkout_failed", error=str(exc))
            complete = False
    files = sorted({t.split("::", 1)[0] for t in scoped})
    try:
        candidates = (
            await _graph_candidates(
                session,
                repo_id,
                files,
                pytest_texts=texts,
                read_source=read_source,
                tests_only=True,
                cache_dir=cache_dir,
            )
        ).candidates
    except Exception as exc:  # the walk's own answer stands: every test under each scope
        log.debug("narrow_scopes_failed", error=str(exc))
        candidates = {}
        complete = False
    runnable = runnable_tests(test_files)
    out: dict[str, list[str]] = {}
    for target, tests in scoped.items():
        scopes = [x for x in tests if scope_kind(x)]
        dirs = {str(PurePosixPath(s).parent) for s in scopes}
        picked = [t for t, _ in candidates.get(target.split("::", 1)[0], ())]
        under = [t for t in picked if any(d == "." or t.startswith(f"{d}/") for d in dirs)]
        kept = [x for x in tests if not scope_kind(x)]
        out[target] = expand_test_scopes([*kept, *(under or scopes)], test_files, runnable)
    return out, complete
