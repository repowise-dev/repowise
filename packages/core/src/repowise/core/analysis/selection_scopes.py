"""Scopes: what a changed file runs when every test is more than it can reach.

:func:`~.test_selection.select_tests` runs everything for a file whose tests
are unknown. For four kinds the reach is known, and :func:`trigger_scopes`
names it as a :class:`Scope`:

- A manifest, lockfile or runner config runs its ecosystem's tests. A JS
  package (``package.json``, its lockfile) or a Go module runs those under its
  directory plus every test reaching code there; the rest run the whole
  ecosystem, because one environment serves every package (a venv, a bundle)
  or the file applies far from its directory (tsconfig ``extends``, a runner
  config whose globs reach other trees). Cargo stays a full run: Rust unit
  tests live inside source files, which no selection lists.
- A production ``__init__.py`` runs the tests reaching any module under its
  directory: importing one runs it, whatever the diff.
- An asset runs the tests reaching the code that names it. A doc, template,
  stylesheet or image nothing names runs the tests of the package holding it;
  prose that nothing names, no package holds and no code shares a top-level
  directory with needs no tests, as a doc does; a query or data file nothing
  names keeps its full run (a test may glob it).
  Other non-code files, dotfiles and root-level data configure tools, not
  code, and keep their full run too.
- A data file under ``fixtures/`` or ``testdata/`` runs the test code reading
  it: the code naming the file, or for a file in a fixture tree the code
  naming the tree (:mod:`~.fixture_readers`). It keeps its full run when no
  reader is found or code outside the test trees names it.
- A code file the change adds (:func:`new_file_scope`) runs the tests of the
  changed files naming it and of the existing code beside it.

A scope also runs the tests reaching each file that names the changed one, so
a test reading ``package.json`` as data is kept. An ecosystem scope already
holds its own ecosystem's code under its root, so only the namers outside it
are traced; more than :data:`MAX_NAMERS` of those that are not tests
themselves (or of an asset's) run everything, a bound on the walk's cost. Package
roots are read from the tracked paths the caller already holds, which list
every manifest (the indexed file list misses some; see
:mod:`~repowise.core.ingestion.package_roots`). Ceilings: code that globs a
directory instead of naming a file, and code reading a manifest through a
name it builds, are not seen.
"""

from __future__ import annotations

import functools
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from pathlib import PurePosixPath

import pathspec

from ..code_origin import is_migration_path
from ..ingestion.languages.registry import REGISTRY as _LANG_REGISTRY
from ..support_paths import DOC_EXTENSIONS, TEMPLATE_EXTENSIONS
from ..test_paths import is_test_related_path
from ..test_runners import JS_SUFFIXES, PYTHON_SUFFIXES
from .test_selection import (
    NO_TESTS_NEEDED,
    PACKAGE_INIT_REASON,
    SHARED_TEST_DATA_REASON,
    TestSelectionConfig,
    full_run_on_spec,
    full_run_reason,
    is_code_file,
    is_documentation,
    is_ordinary_module,
    is_runnable_test,
)

# Non-test namers past this many run everything. Set from the walk's cost, not
# from how useful the subset is: 170 namers (630 routes) walk in about 6 s on a
# 20k-file repository, inside the agent tools' 30 s budget. Ceiling: past it a
# full run is the answer; bounding the walk by a time budget instead of a count
# is the upgrade.
MAX_NAMERS = 200

#: The basis of a fixture data file that runs the test code reading it.
FIXTURE_READERS = "fixture-readers"
#: The basis of a code file the change adds (:func:`new_file_scope`).
NEW_FILE = "new-file"

_JVM = (".java", ".kt", ".kts", ".scala", ".groovy")


def _declared(tag: str) -> tuple[str, ...]:
    """The manifests and lockfiles the language registry declares for *tag*."""
    spec = _LANG_REGISTRY.get(tag)
    return (*spec.manifest_files, *spec.lock_files) if spec else ()


# (ecosystem, test suffixes, scoped to the file's directory, gitwildmatch
# patterns). Manifest and lockfile names come from the language registry; the
# rest are runner, workspace and toolchain configs no spec declares. Each
# pattern is also a full-run trigger (``_FULL_RUN_GROUPS``), so a file no scope
# covers still runs everything; a test pins the two lists.
ECOSYSTEMS: tuple[tuple[str, tuple[str, ...], bool, tuple[str, ...]], ...] = (
    ("JavaScript", JS_SUFFIXES, True, _declared("javascript")),
    (
        "JavaScript",
        JS_SUFFIXES,
        False,
        (
            *("tsconfig*.json", "jest.config.*", "vitest.config.*", "vite.config.*"),
            *("pnpm-workspace.yaml", ".nvmrc", ".node-version", ".npmrc", ".yarnrc"),
            ".yarnrc.yml",
        ),
    ),
    (
        "Python",
        PYTHON_SUFFIXES,
        False,
        (
            *_declared("python"),
            *("Pipfile", "Pipfile.lock", "requirements*.txt", "constraints*.txt"),
            *("requirements*.in", "constraints*.in", "**/requirements/**", "pytest.ini"),
            *("tox.ini", "noxfile.py", ".python-version"),
        ),
    ),
    ("Go", (".go",), True, _declared("go")),
    ("Go", (".go",), False, ("go.work", "go.work.sum")),
    ("Ruby", (".rb",), False, _declared("ruby")),
    ("PHP", (".php",), False, _declared("php")),
    ("JVM", _JVM, False, (*_declared("java"), "settings.gradle*")),
)
_ECOSYSTEM_SPECS = tuple(
    (lang, suffixes, scoped, pathspec.PathSpec.from_lines("gitwildmatch", globs))
    for lang, suffixes, scoped, globs in ECOSYSTEMS
)

# Assets the package holding them stands for when no code names them. ``.txt``
# counts only as documentation (``docs/``, root README-like files): elsewhere
# it may be a pinned dependency list.
_OWNED = frozenset(
    {".md", ".mdx", ".rst", ".adoc", ".markdown", ".html", ".htm"}
    | TEMPLATE_EXTENSIONS
    | {".css", ".scss", ".sass", ".less"}
    | {".svg", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico"}
)
# Prose that needs no tests when nothing names it and no package holds it, as
# under ``docs/``. Not ``.txt``: outside docs it is mostly data read by
# convention or a glob (a Spring ``banner.txt``, a dependency baseline). MDX
# counts: the components it imports are code with their own tests, and a page
# no code names is read only by the site build.
_PROSE = (DOC_EXTENSIONS - {".txt"}) | {".markdown"}
# Assets only a naming file stands for: a test may glob a query or data file.
# Data only below the root: a root-level ``*.yaml`` or ``*.json`` configures a tool.
_NAMED_ONLY = frozenset({".scm", ".graphql", ".gql", ".sql"})
_DATA = frozenset({".json", ".yaml", ".yml", ".csv", ".sha256"})


@dataclass(frozen=True)
class Scope:
    """The tests a changed file runs in place of every test.

    Every known test under *root* whose suffix is in *suffixes* (any test when
    empty; none when *root* is ``None``), plus the tests reaching each file in
    *reach* and in *namers*. *reach* is production code under *root*, which
    may have no test of its own; a namer is code naming the file, so a namer no
    test reaches leaves the file's tests unknown. *run_all* says why the file
    runs everything after all.
    """

    why: str
    basis: str
    root: str | None = None
    suffixes: tuple[str, ...] = ()
    reach: tuple[str, ...] = ()
    namers: tuple[str, ...] = ()
    run_all: str | None = None

    @property
    def routes(self) -> tuple[str, ...]:
        """The files whose reaching tests the selection needs from the graph."""
        return () if self.run_all else (*self.reach, *self.namers)

    @property
    def needs_no_tests(self) -> bool:
        """Whether the file is skipped like documentation."""
        return self.basis == NO_TESTS_NEEDED


def needs_namers(
    path: str, config: TestSelectionConfig, project_dirs: Collection[str] | None = None
) -> bool:
    """Whether :func:`trigger_scopes` needs to know who names *path*.

    *project_dirs* are :func:`~.test_selection.project_dirs`, as for the
    functions below; ``None`` lets a file's name decide.
    """
    if is_fixture_data(path, config):
        return True
    if is_test_related_path(path) or _configured(path, config):
        return False
    return _ecosystem(path, project_dirs) is not None or (
        full_run_reason(path, project_dirs=project_dirs) is None and _is_asset(path)
    )


def is_fixture_data(path: str, config: TestSelectionConfig) -> bool:
    """Whether *path* is a data file in a fixtures directory, which the tests reading it can name.

    Fixture code stays a full run: a test may import it by module name, which
    no file name search sees.
    """
    return (
        full_run_reason(path) == SHARED_TEST_DATA_REASON
        and not is_code_file(path)
        and not _configured(path, config)
    )


def is_manifest(path: str) -> bool:
    """A manifest, lockfile or runner config: nothing includes it, so its namers write its path."""
    return _ecosystem(path) is not None


def keeps_full_run(
    path: str, config: TestSelectionConfig, project_dirs: Collection[str] | None = None
) -> bool:
    """Whether *path* runs everything whatever names it, so no namer search can help."""
    why = full_run_reason(path, config.full_run_on, project_dirs)
    if why is None or is_fixture_data(path, config):
        return False
    if is_test_related_path(path) or _configured(path, config):
        return True
    return why != PACKAGE_INIT_REASON and _ecosystem(path, project_dirs) is None


def trigger_scopes(
    paths: Iterable[str],
    tracked: Collection[str],
    namers: Mapping[str, Collection[str]],
    config: TestSelectionConfig,
    project_dirs: Collection[str] | None = None,
) -> dict[str, Scope]:
    """The :class:`Scope` each of *paths* runs instead of every test, where it has one.

    *tracked* are the checkout's files; *namers* maps a file to every file
    naming it (:func:`~.test_selection.file_namers`). A path with no scope
    keeps its rule.
    """
    tree = _Tree(tuple(tracked))
    out: dict[str, Scope] = {}
    for path in paths:
        named = tuple(namers.get(path, ()))
        if scope := _trigger_scope(path, tree, named, config, project_dirs):
            out[path] = scope
    return out


class _Tree:
    """The checkout's production code and package roots, each worked out once and only if asked."""

    def __init__(self, tracked: tuple[str, ...]) -> None:
        self.tracked = tracked
        self._under: dict[tuple[str, tuple[str, ...]], tuple[str, ...]] = {}

    @functools.cached_property
    def code(self) -> tuple[str, ...]:
        return tuple(
            sorted(p for p in self.tracked if is_code_file(p) and not is_test_related_path(p))
        )

    @functools.cached_property
    def roots(self) -> set[str]:
        from ..ingestion.package_roots import package_roots_from_paths

        return package_roots_from_paths(set(self.tracked))

    def code_under(self, root: str, suffixes: tuple[str, ...]) -> tuple[str, ...]:
        key = (root, suffixes)
        if key not in self._under:
            self._under[key] = tuple(
                p
                for p in self.code
                if _is_under(p, root) and (not suffixes or p.lower().endswith(suffixes))
            )
        return self._under[key]

    def beside_code(self, path: str) -> bool:
        """Whether code shares *path*'s top-level directory (at the root: sits directly in it).

        Prose there may be loaded by a directory walk (``src/pkg/prompts/*.md``
        read by ``src/pkg/loader.py``), so it is not skipped.
        """
        parts = PurePosixPath(path).parts
        if len(parts) == 1:
            return any("/" not in p for p in self.code)
        return bool(self.code_under(parts[0], ()))

    def owner(self, path: str) -> str | None:
        """The deepest package root holding *path*, never the repository root."""
        from ..ingestion.package_roots import module_for

        owner = module_for(path, self.roots)
        return owner if owner in self.roots else None


def _trigger_scope(
    path: str,
    tree: _Tree,
    namers: tuple[str, ...],
    config: TestSelectionConfig,
    project_dirs: Collection[str] | None,
) -> Scope | None:
    if _configured(path, config):
        return None  # the config asked for a full run
    if is_fixture_data(path, config):
        return _readers_scope(namers)
    why = full_run_reason(path, project_dirs=project_dirs)
    if is_test_related_path(path) or why == SHARED_TEST_DATA_REASON:
        return None  # read by tests anywhere: the test-tree rule decides
    if eco := _ecosystem(path, project_dirs):
        return _ecosystem_scope(path, eco, tree, namers)
    if why == PACKAGE_INIT_REASON:
        return _package_scope(path, tree)
    if why is not None or not _is_asset(path):
        return None
    return _named_scope(path, tree, namers)


def _readers_scope(readers: tuple[str, ...]) -> Scope | None:
    """The test code reading a fixture data file, or ``None`` to keep its full run.

    *readers* come from :func:`~.fixture_readers.with_data_file_readers`, which
    leaves out a file no test code reads or code outside the test trees names.
    """
    if not readers or _too_many(readers):
        return None
    return Scope(f"it is read by {_some(readers)}", FIXTURE_READERS, namers=readers)


def _configured(path: str, config: TestSelectionConfig) -> bool:
    return bool(config.full_run_on) and full_run_on_spec(config.full_run_on).match_file(path)


def _ecosystem(
    path: str, project_dirs: Collection[str] | None = None
) -> tuple[str, tuple[str, ...], bool] | None:
    if is_ordinary_module(path, project_dirs):
        return None
    for lang, suffixes, scoped, spec in _ECOSYSTEM_SPECS:
        if spec.match_file(path):
            return lang, suffixes, scoped
    return None


def _suffix(path: str) -> str:
    return PurePosixPath(path).suffix.lower()


def _is_asset(path: str) -> bool:
    p = PurePosixPath(path)
    if p.name.startswith(".") or is_code_file(path):
        return False
    suffix = _suffix(path)
    return (
        suffix in _OWNED
        or suffix in _NAMED_ONLY
        or (suffix in _DATA and len(p.parts) > 1)
        or is_documentation(path)
    )


def _too_many(namers: tuple[str, ...]) -> str | None:
    """Why *namers* are too many to trace, or ``None``.

    A namer that is itself a test is selected as it stands, so only the rest,
    whose tests take a walk to find, count.
    """
    walked = [n for n in namers if not is_runnable_test(n)]
    if len(walked) <= MAX_NAMERS:
        return None
    return f"{len(walked)} non-test files name it, more than the {MAX_NAMERS} worth tracing"


def _ecosystem_scope(
    path: str, eco: tuple[str, tuple[str, ...], bool], tree: _Tree, namers: tuple[str, ...]
) -> Scope:
    lang, suffixes, scoped = eco
    root = str(PurePosixPath(path).parent) if scoped else "."
    if root == ".":
        why = f"it can change any {lang} test"
        reach: tuple[str, ...] = ()
    else:
        why = f"it can change the {lang} tests under {root}/ and those reaching its code"
        reach = tree.code_under(root, suffixes)
    outside = tuple(n for n in namers if not _holds(root, suffixes, n))
    if outside:
        why += f", and {_some(outside)} names it"
    return Scope(why, "ecosystem", root, suffixes, reach, outside, _too_many(outside))


def _holds(root: str, suffixes: tuple[str, ...], namer: str) -> bool:
    """Whether an ecosystem scope runs *namer*'s tests already: its own code or test under *root*.

    A test helper there is not held: only the tests importing it run it.
    """
    if not (_is_under(namer, root) and namer.lower().endswith(suffixes)):
        return False
    return is_runnable_test(namer) or not is_test_related_path(namer)


def _package_scope(path: str, tree: _Tree) -> Scope | None:
    root = str(PurePosixPath(path).parent)
    if root == ".":
        return None
    return Scope(
        f"every import of a module under {root}/ runs it",
        "package-importers",
        root,
        PYTHON_SUFFIXES,
        tree.code_under(root, PYTHON_SUFFIXES),
    )


def _named_scope(path: str, tree: _Tree, namers: tuple[str, ...]) -> Scope | None:
    """Code naming *path* reads it; else the package holding it is the closest owner.

    A namer inside the owning package is trusted alone. A name written only
    outside it may be another file's (``layout.css`` is a common name), so the
    owner's tests run beside the namers'. Only a doc, template, stylesheet or
    image falls back to its owner when nothing names it.
    """
    if namers and not all(is_code_file(n) for n in namers):
        return None  # a doctest glob: the doc is a test
    if not namers and is_documentation(path):
        return None  # a doc no code names needs no tests
    if too_many := _too_many(namers):
        return Scope(f"it is named by {_some(namers)}", "named-by", run_all=too_many)
    owner = tree.owner(path)
    if not namers and owner is None and not tree.beside_code(path):
        # Ceiling: a test globbing prose or migrations away from code is not
        # seen, as under docs/. A migration beside code (a runner embedding its
        # directory) keeps its rule.
        if _suffix(path) in _PROSE:
            return Scope("prose no code names and no package holds", NO_TESTS_NEEDED)
        if is_migration_path(path):
            return Scope("a migration no code names and no package holds", NO_TESTS_NEEDED)
    if namers and (owner is None or any(_is_under(n, owner) for n in namers)):
        return Scope(f"it is named by {_some(namers)}", "named-by", namers=namers)
    if owner is None or not (namers or _suffix(path) in _OWNED):
        return None
    why = f"it belongs to the package at {owner}/"
    if namers:
        why += f" and is named by {_some(namers)}"
    return Scope(why, "owner-package", owner, (), tree.code_under(owner, ()), namers)


def new_file_scope(
    path: str, namers: tuple[str, ...], beside: tuple[str, ...], siblings: int
) -> Scope:
    """The tests a code file new in the change runs: no index has seen it.

    New code runs only when something loads it: a file naming it (an import,
    a registry entry) or a loader of its directory (migrations, plugins,
    framework routes). So the tests reaching *path* itself, the changed files
    naming it (*namers*) and the *siblings* existing code files beside it
    (*beside*: the routes standing for them) stand for it. With no namer and
    no sibling it runs everything. Ceiling: code loading it from another
    directory by a name it builds is not seen.
    """
    where = str(PurePosixPath(path).parent)
    found = []
    if namers:
        found.append(f"named by {_some(namers)}")
    if siblings:
        place = "the repository root" if where == "." else f"{where}/"
        found.append(f"beside {siblings} existing code file(s) in {place}")
    why = "it is new in this change"
    if not found:
        return Scope(
            why,
            NEW_FILE,
            run_all=f"{why}, no changed file names it and no existing code sits beside it",
        )
    return Scope(f"{why}, {' and '.join(found)}", NEW_FILE, reach=(path, *namers, *beside))


def _some(paths: tuple[str, ...]) -> str:
    return paths[0] if len(paths) == 1 else f"{paths[0]} and {len(paths) - 1} more"


def _is_under(path: str, root: str) -> bool:
    return root == "." or path.startswith(f"{root}/")
