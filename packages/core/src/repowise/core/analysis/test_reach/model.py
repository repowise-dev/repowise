"""The rows a reach walk answers with, the constants it walks by, and its test order."""

from __future__ import annotations

import sys
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Literal, NamedTuple

from repowise.core.analysis.execution_graph import UNRELIABLE_EXECUTION_ORIGINS
from repowise.core.ingestion.symbol_identity import file_of_symbol
from repowise.core.test_paths import (
    names_test_for,
    paired_test_names,
    qualified_test_leads,
    qualifier_cuts,
)

# How many call hops a test may take and still be said to reach a file. The walk
# saturates here; see the Depth section of the package docstring.
DEFAULT_CALL_DEPTH = 3

# How many import hops the weaker fallback tier may take. Still the measured
# choice; a blanket second hop costs more than it buys.
DEFAULT_MAX_DEPTH = 1

# Call edges whose resolver only matched a name. See the Confidence section.
UNRELIABLE_CALL_ORIGINS = UNRELIABLE_EXECUTION_ORIGINS

# Cap on how many test files one target reports. The consumers all cut their
# own lists shorter; the cap exists so a helper called from every test in the
# suite cannot produce an unbounded intermediate.
MAX_TESTS_PER_TARGET = 50

# A call-tier test this many hops out, from one test function, through a hub
# (:func:`~.hubs.call_hub_files`), reaches the target the way every test does: by
# calling into the hub. Such a row is tagged ``transitive``.
TRANSITIVE_HOPS = 3

# Which tier answered. The CLI prints this so a reader can tell "this test runs
# into the file" from the weaker "this test imports it".
# ``name-match`` is weaker still: a test named for the file, with no edge.
# ``changed-test`` is a test the change adds or edits that names or imports the
# file; ``inline`` is a file carrying its own tests (Rust ``#[cfg(test)]``, a Go
# ``_test.go`` beside it).
ReachedVia = Literal["call-graph", "import-graph", "name-match", "changed-test", "inline"]

# What can be said about one file's tests:
# ``reached``    some test reaches it (the row says which, and how);
# ``cannot_tell`` only a longer chain of imports leads from a test to it, in a
#                language where that is no evidence either way
#                (:func:`chain_says_nothing`);
# ``unreached``  every walk misses it, so "no test reaches this" is a claim;
# ``new``        the index has never seen the file;
# ``no_signal``  the index holds no tests, so silence proves nothing;
# ``type_only``  it declares only types: there is nothing for a test to run;
# ``mocked_only`` every test that reaches it replaces it with a double, so
#                none is shown to run it, and nothing says none could.
ReachState = Literal[
    "reached",
    "cannot_tell",
    "unreached",
    "new",
    "no_signal",
    "type_only",
    "mocked_only",
    "not_applicable",
]

# A chain of Java imports from a test to a file runs nothing: a class loads when
# something uses it. C# loads the same way, but a framework there often starts
# the code, so the chain stays an open question.
_LAZILY_LOADED = (".java",)


def chain_says_nothing(path: str) -> bool:
    """Whether a chain of imports from a test leaves *path*'s tests an open question."""
    return not path.lower().endswith(_LAZILY_LOADED)


class ReachDistance(NamedTuple):
    """How a test reached a seed: the fewest call hops, and how many of the
    test's symbols made a call at that depth."""

    hops: int
    callers: int


@dataclass(frozen=True)
class ReachedBy:
    """Tests reaching one target, and which tier found them.

    ``total`` is how many the walk actually found, before
    ``MAX_TESTS_PER_TARGET`` trimmed ``tests``. A surface that prints
    ``len(tests)`` as the answer is stating a cap as a measurement. The cut keeps
    the closest tests (:func:`rank_reaching`). Carry the total and say the bound.
    """

    tests: list[str]
    via: ReachedVia
    total: int = 0
    # Internal uncapped identities let downstream aggregators de-duplicate one
    # test that reaches several targets while public lists remain bounded.
    all_tests: tuple[str, ...] | None = None
    # How close each test came, for the call tier only: the import and name
    # tiers have no hop count to report.
    reach: Mapping[str, ReachDistance] | None = None
    # Import tier only: the files each test was reached through, i.e. the
    # dependencies of that test on the route to the target.
    entries: Mapping[str, frozenset[str]] | None = None
    # Call tier, when the walk was told the hubs: tests that reach the target
    # only through a hub, at ``TRANSITIVE_HOPS`` or more from one test function.
    # Listed after every other test; still reaching, so never dropped.
    transitive: frozenset[str] = frozenset()


@dataclass(frozen=True)
class ReachRow:
    """One file's :data:`ReachState`, with the evidence when it is ``reached`` or ``mocked_only``."""

    state: ReachState
    reached: ReachedBy | None = None
    # ``mocked_only``: the tests that reach the file and replace it.
    mocked_by: tuple[str, ...] = ()


def capped(
    target: str,
    tests: Iterable[str],
    via: ReachedVia,
    *,
    reach: Mapping[str, ReachDistance] | None = None,
    direct: Collection[str] = frozenset(),
    changed: Collection[str] = frozenset(),
    edited: Collection[str] | None = None,
    entries: Mapping[str, frozenset[str]] | None = None,
    transitive: Collection[str] = frozenset(),
    rank: bool = True,
) -> ReachedBy:
    """*tests* ranked by :func:`rank_reaching`, then cut to ``MAX_TESTS_PER_TARGET``."""
    if rank:
        ordered = tuple(
            rank_reaching(
                target,
                tests,
                reach=reach,
                direct=direct,
                changed=changed,
                edited=edited,
                transitive=transitive,
            )
        )
    else:
        ordered = tuple(sorted(tests))
    return ReachedBy(
        list(ordered[:MAX_TESTS_PER_TARGET]),
        via,
        len(ordered),
        ordered,
        reach,
        entries,
        frozenset(transitive),
    )


def rank_reaching(
    target: str,
    tests: Iterable[str],
    *,
    reach: Mapping[str, ReachDistance] | None = None,
    direct: Collection[str] = frozenset(),
    changed: Collection[str] = frozenset(),
    edited: Collection[str] | None = None,
    transitive: Collection[str] = frozenset(),
) -> list[str]:
    """*tests* reaching *target*, the likeliest to exercise it first. Cap after this.

    In turn: a test in *changed* (the change edits it), a test not in
    *transitive* (one reaching only through a hub), fewer call hops
    (*reach*; a test without one sorts after every test with one), a test in
    *direct* (it imports or calls *target* itself), more of the test's
    functions at that distance, then by name: the test named for *target*,
    the one mirroring more of its directories, and the path. Targets, tests
    and *changed* may be ``path::name`` ids; every key reads the file part.
    """
    path_of = file_of_symbol(target)
    names = paired_test_names(path_of)
    dirs = _directories(path_of)
    reach = reach or {}
    if edited is None:
        edited = {file_of_symbol(c) for c in changed}

    def key(test: str) -> tuple[bool, bool, int, bool, int, bool, int, str]:
        path = file_of_symbol(test)
        distance = reach.get(test) or reach.get(path)
        return (
            path not in edited,
            test in transitive or path in transitive,
            distance.hops if distance else sys.maxsize,
            test not in direct and path not in direct,
            -distance.callers if distance else 0,
            path.rsplit("/", 1)[-1] not in names,
            -len(dirs & _directories(path)),
            test,
        )

    return sorted(tests, key=key)


@lru_cache(maxsize=65536)
def _directories(path: str) -> frozenset[str]:
    """The directory names in *path*: a test is ranked once per file it reaches."""
    return frozenset(path.split("/")[:-1])


def _owners(
    all_files: Collection[str],
    by_name: Mapping[str, list[str]],
    tests_by_dir_and_name: Mapping[tuple[str, str], list[str]],
) -> tuple[dict[str, set[str]], Collection[str]]:
    """Each test that belongs to some files of its name only: a sibling, else
    the ones it mirrors most (:func:`tests_matching_by_name`); and the test
    names some file pairs with exactly."""
    owned_by: dict[str, set[str]] = {}
    sources_by_name: dict[str, set[str]] = {}
    for source in all_files:
        dir_path, _, _ = source.rpartition("/")
        for name in paired_test_names(source):
            if source not in by_name.get(name, (source,)):
                sources_by_name.setdefault(name, set()).add(source)
            siblings = [t for t in tests_by_dir_and_name.get((dir_path, name), ()) if t != source]
            for test in siblings:
                owned_by.setdefault(test, set()).add(source)
    unowned = (
        (test, rivals)
        for name, rivals in sources_by_name.items()
        if len(rivals) > 1
        for test in by_name[name]
        if test not in owned_by
    )
    for test, rivals in unowned:
        nearest = _mirrored_most(test, rivals)
        if len(nearest) < len(rivals):
            owned_by[test] = nearest
    return owned_by, sources_by_name.keys()


def _mirrored_most(test: str, sources: Collection[str]) -> set[str]:
    """The *sources* sharing the most directory names with *test*; all of them on a tie at none."""
    dirs = set(test.split("/")[:-1])
    shared = {s: len(dirs & set(s.split("/")[:-1])) for s in sources}
    best = max(shared.values(), default=0)
    return {s for s, n in shared.items() if n == best} if best else set(sources)


_ByLead = dict[tuple[str, str], dict[str, list[str]]]


@dataclass
class _QualifiedNames:
    """Tests by each start of their name a qualifier may follow
    (:func:`qualifier_cuts`), per directory and per directory name on their
    path, so a target looks up its leads instead of scanning. Built once per
    :func:`tests_matching_by_name` call; the last two maps fill as targets ask."""

    exact_names: Collection[str]
    files_by_dir: dict[str, list[str]]
    in_dir: _ByLead = field(default_factory=dict)
    under: _ByLead = field(default_factory=dict)
    leads_by_dir: dict[str, dict[str, list[str]]] = field(default_factory=dict)
    beside: dict[str, bool] = field(default_factory=dict)

    @classmethod
    def index(
        cls, test_files: Collection[str], all_files: Collection[str], exact_names: Collection[str]
    ) -> _QualifiedNames:
        files_by_dir: dict[str, list[str]] = {}
        for path in all_files:
            files_by_dir.setdefault(path.rpartition("/")[0], []).append(path)
        names = cls(exact_names, files_by_dir)
        for path in test_files:
            dir_path, _, name = path.rpartition("/")
            for cut in qualifier_cuts(name):
                names.in_dir.setdefault((dir_path, cut), {}).setdefault(name, []).append(path)
                for segment in set(dir_path.split("/")):
                    names.under.setdefault((segment, cut), {}).setdefault(name, []).append(path)
        return names

    def tests_for(self, target: str) -> list[str]:
        """Tests with a qualified name for *target*, as far as
        :func:`tests_matching_by_name` lets one reach."""
        dir_path = target.rpartition("/")[0]
        parent = dir_path.rpartition("/")[2]
        index, key = (self.in_dir, dir_path) if parent in ("", "src") else (self.under, parent)
        candidates = {
            name: paths
            for lead in qualified_test_leads(target)
            for name, paths in index.get((key, lead), {}).items()
            if name not in self.exact_names
        }
        found: list[str] = []
        for name, paths in candidates.items():
            if names_test_for(paths[0], target, self._claimants(name, dir_path)):
                found += [
                    path
                    for path in paths
                    if path.rpartition("/")[0] == dir_path or not self._named_beside(path)
                ]
        return found

    def _claimants(self, name: str, dir_path: str) -> list[str]:
        """The files in *dir_path* whose lead starts *name* where a qualifier may
        follow: with exact names out, the only files a qualified name can be for."""
        if dir_path not in self.leads_by_dir:
            leads = self.leads_by_dir[dir_path] = {}
            for path in self.files_by_dir.get(dir_path, ()):
                for lead in qualified_test_leads(path):
                    leads.setdefault(lead, []).append(path)
        leads = self.leads_by_dir[dir_path]
        return [path for cut in qualifier_cuts(name) for path in leads.get(cut, ())]

    def _named_beside(self, test: str) -> bool:
        """*test* sits beside a file it names, so it is that file's, as an exact
        name beside its file is (#5159)."""
        if test not in self.beside:
            dir_path, _, name = test.rpartition("/")
            siblings = self._claimants(name, dir_path)
            self.beside[test] = any(
                names_test_for(test, other, siblings) for other in siblings if other != test
            )
        return self.beside[test]


def tests_matching_by_name(
    targets: list[str], test_files: Collection[str], indexed_files: Collection[str] = ()
) -> dict[str, ReachedBy]:
    """Tests named for each target by convention: the fallback when no edge answered.

    An unresolved graph (dynamic client, unindexed framework) leaves
    ``tests/test_x.py`` with no edge to ``x.py``; "unknown" there argues
    against a change a test guards.  A test beside a source file it names,
    exactly or with a qualifier, is owned by that sibling, though:
    ``a/index.test.ts`` is not evidence for every other ``index.ts`` in the
    repository.  A test elsewhere goes to the
    files of its name whose directories it mirrors most
    (``tests/providers/test_registry.py`` to ``providers/registry.py``, not
    ``dynamic_hints/registry.py``); when none shares a directory with it, every
    one keeps the cross-directory fallback.

    A qualified name (:func:`names_test_for`: ``test_analyzer_golden.py`` for
    ``dead_code/analyzer.py``) counts only in the target's directory or under a
    directory named like the target's own (``tests/dead_code/``), and never
    when some file has that test's exact name.  ``src`` is too common a name
    for that second reach: under it only the target's directory counts.
    """
    all_files = set(targets) | set(test_files) | set(indexed_files)
    by_name: dict[str, list[str]] = {}
    tests_by_dir_and_name: dict[tuple[str, str], list[str]] = {}
    for path in test_files:
        dir_path, _, name = path.rpartition("/")
        by_name.setdefault(name, []).append(path)
        tests_by_dir_and_name.setdefault((dir_path, name), []).append(path)

    owned_by, exact_names = _owners(all_files, by_name, tests_by_dir_and_name)
    qualified = _QualifiedNames.index(test_files, all_files, exact_names)
    out: dict[str, ReachedBy] = {}
    for target in targets:
        found = [
            path
            for name in paired_test_names(target)
            for path in by_name.get(name, ())
            if path not in owned_by or target in owned_by[path]
        ]
        found += qualified.tests_for(target)
        if found:
            out[target] = capped(target, found, "name-match")
    return out


#: Prefixes that name a module for its slot in a dispatch table, not for
#: its subject, so its tests are named after the subject alone: ``tool_dead_code``
#: is tested by ``test_dead_code``, not ``test_tool_dead_code``.
_ROLE_PREFIXES = ("tool_", "get_")

#: Below this, a stripped stem is too generic to be evidence of anything.
_MIN_STEM_LENGTH = 3


def _subject_names(path: str) -> list[str]:
    """*path*, and *path* with a dispatch-role prefix stripped from its file name."""
    head, _, name = path.rpartition("/")
    stem = name.split(".", 1)[0]
    out = [path]
    for prefix in _ROLE_PREFIXES:
        if stem.startswith(prefix) and len(stem) - len(prefix) >= _MIN_STEM_LENGTH:
            out.append(f"{head}/{name[len(prefix):]}" if head else name[len(prefix) :])
    return out


def tests_named_for(
    paths: Iterable[str], test_files: Collection[str], indexed_files: Collection[str] = ()
) -> dict[str, ReachedBy]:
    """:func:`tests_matching_by_name`, each path also tried without its dispatch-role prefix.

    The stripped names of the whole index compete for a test, not only those of
    *paths*, so the answer for a path never depends on what else was asked.
    """
    subjects = {p: _subject_names(p) for p in paths}
    everywhere = {n for p in indexed_files for n in _subject_names(p)}
    named = tests_matching_by_name(
        sorted({n for names in subjects.values() for n in names}), test_files, everywhere
    )
    out: dict[str, ReachedBy] = {}
    for path, names in subjects.items():
        hits = [named.get(n) for n in names]
        tests = tuple(dict.fromkeys(t for hit in hits if hit for t in hit.all_tests or hit.tests))
        if tests:
            out[path] = ReachedBy(
                list(tests[:MAX_TESTS_PER_TARGET]), "name-match", len(tests), tests
            )
    return out


def tests_to_update(
    changed_files: list[str],
    runnable: Collection[str],
    importers: Mapping[str, Iterable[str]],
    co_changed: Iterable[str | None],
    is_test: Callable[[str], bool],
) -> list[dict[str, str]]:
    """Test files a change will probably need edited, strongest reason first.

    ``imports``: a test whose own code imports or references a changed file
    (*importers*, by changed file), *runnable* ones first. It counts when
    *runnable* holds it or *is_test* says it is a test the runner model could
    not name (a ``*.jest.ts`` under a custom ``testMatch``): the import is the
    evidence. ``name_pair``: a runnable test named for a changed file
    that no test imports, the fallback for an unresolved graph, never beside
    an import (``tests/browser/test_installation.py`` is not a test of
    ``solver/installation.py`` that ``tests/app/test_installation.py``
    imports). ``co_change``: a runnable test that changes with it in history.
    A path keeps its first reason. Never a changed file.
    """
    changed = set(changed_files)
    held = set(runnable)
    runnable = held - changed
    imported: list[str] = []
    unimported: list[str] = []
    for source in changed_files:
        tests = [t for t in importers.get(source, ()) if t in held or is_test(t)]
        # A test already in the change still answers for its file: no fallback.
        (imported if tests else unimported).append(source)
    importing = {t for s in imported for t in importers.get(s, ()) if t not in changed}
    # Runnable importers lead across every changed file, so a cut list keeps them.
    ordered: list[tuple[str, str]] = [
        (t, "imports")
        for t in sorted(
            (t for t in importing if t in runnable or is_test(t)),
            key=lambda t: (t not in runnable, t),
        )
    ]
    # Every changed file is the matcher's context, so a test owned by one changed
    # ``index.ts`` is never handed to another as its name pair.
    named = tests_matching_by_name(changed_files, sorted(runnable)) if unimported else {}
    ordered += [
        (path, "name_pair")
        for source in unimported
        if source in named
        for path in (named[source].all_tests or named[source].tests)
    ]
    ordered += [(path, "co_change") for path in co_changed if path in runnable]
    rows: dict[str, str] = {}
    for path, reason in ordered:
        rows.setdefault(path, reason)
    return [{"path": path, "reason": reason} for path, reason in rows.items()]
