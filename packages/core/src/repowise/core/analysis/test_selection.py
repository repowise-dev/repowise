"""Pick the tests a change needs to run, or say why it needs them all.

``repowise impacted-tests`` names the tests that cover or reach each changed
file. A CI job can only trust that as a subset when every part of the answer
is positively known, so :func:`select_tests` fails closed: anything it cannot
vouch for answers "run everything", and the answer always says why. A full run
is chosen when any of these hold:

1. there is no change to select from;
2. a changed or deleted file can change any test: a dependency lock or
   manifest no ecosystem scope covers, build configuration (a Makefile, a
   Dockerfile, a ``setup.py`` at a project root), runtime or package manager
   configuration (``.nvmrc``, ``.tool-versions``), a shared test helper, CI
   config, Repowise's own config, or a path listed in ``tests.full_run_on``;
3. a changed or deleted file sits in a test tree but is not code (data, a
   snapshot, a golden file), or is a helper module no test imports;
4. a changed file is neither code nor documentation and has no scope (below),
   or its scope finds no test, or a file naming it has no known test;
5. a changed code file has no known test, only a filename guess names one, or
   a route to it passes through a test helper no test imports (unless every
   known test is selected anyway), or any Python
   test helper while a conftest or pytest config loads by name a plugin that
   may be a module of the repository (its users are unknown);
6. the index is missing, disagrees with itself about its commit, or its graph
   could not be read; or the files changed between its commit and the base are
   unknown, too many to trace, or include a manifest, lockfile or build config;
7. the per-test map hit its stored row cap;
8. a deleted code file has no known test, or a test the index names is
   missing from the checkout.

Otherwise the subset is the covering tests, the tests the graph shows reaching
the changed files (a changed test, the call graph, the import graph, and a
test importing any module under a package whose ``__init__.py`` reaches them,
which Python runs first: ``package-init``) and
``tests.always_run``, plus every test the graph cannot see into: one not
indexed or with no resolved edge, and one the indexer found listing and reading
files under a source directory or running the project's own command or module
in a child process (it imports one module, but exercises far more). The tests
reaching files whose imports moved between the indexed commit and the base
(:func:`plan_gap`) run too. A test package's ``__init__.py`` or a
``conftest.py`` (changed, deleted, or on a route to a changed file) stands for
every test under its directory, unless :mod:`.conftest_routes` narrows a
conftest the change reaches only through its imports to the tests it can
break. The tests only a scope file on a route stands for are the selection's
``broadcast``: they run, and are counted apart from the tests the change
reaches. So are the tests it reaches only through imports, more than
:data:`IMPORT_CLOSURE_HOPS` files away (``import_closure``). A helper module
tests import stands for the tests that import it, directly or through other helpers (basis
``helper-importers``), which are the files that run it: Python runs the
package file for each module in it, and pytest loads a conftest for each test
at or below it. Only documentation (``docs/`` and the root README, CHANGELOG,
LICENSE and the like, never code), and Markdown, reST or AsciiDoc no package
holds and no code sits beside, that no code names is skipped without a test.

A file whose reach is known runs a scope (:mod:`.selection_scopes`) in place of
everything: a manifest or lockfile its ecosystem's tests, a production
``__init__.py`` the tests reaching the modules under it, an asset the tests
reaching the code naming it or else its package's tests, and a code file the
change adds the tests of the changed files naming it and of the code beside it.

:func:`runner_args` renders a selection as arguments for one test runner; a
full run renders as the :data:`RUN_ALL` sentinel. pytest and go reject it as a
path; jest and vitest treat arguments as patterns and would match nothing, so
a pipeline must branch on the run-all flag rather than rely on the sentinel.
"""

from __future__ import annotations

import fnmatch
import functools
import posixpath
import re
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any

import pathspec

from ..ingestion.languages.registry import REGISTRY as _LANG_REGISTRY
from ..phpunit_roots import PhpunitRoots
from ..pytest_roots import PYTEST_CONFIG_NAMES, PytestRoots
from ..support_paths import DOC_EXTENSIONS
from ..test_paths import (
    is_storybook_path,
    is_test_path,
    is_test_related_path,
    is_test_support_module,
    is_test_support_path,
    nodeid_without_phase,
    paired_test_names,
)
from ..test_runners import HEADER_SUFFIXES, PYTHON_SUFFIXES, TEST_CODE_SUFFIXES, is_code_file

# Runner rendering moved to its owner; these names stay importable from here.
from ..test_runners import RUN_ALL as RUN_ALL
from ..test_runners import RUNNERS as RUNNERS
from ..test_runners import format_args as format_args
from ..test_runners import left_out as left_out
from ..test_runners import resolve_runner as resolve_runner
from ..test_runners import runner_args as runner_args
from ..test_runners import runner_notes as runner_notes

if TYPE_CHECKING:
    from .import_drift import Rewiring
    from .selection_scopes import Scope

SHARED_TEST_DATA_REASON = "shared test data can change any test"
DEPENDENCIES_REASON = "dependencies can change any test"
BUILD_CONFIG_REASON = "build or test configuration can change any test"

# (why it forces a full run, gitwildmatch patterns). The config extends these,
# never replaces them. Ceiling: no opt-out until someone needs one.
_FULL_RUN_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        DEPENDENCIES_REASON,
        (
            "package-lock.json",
            "yarn.lock",
            "pnpm-lock.yaml",
            "bun.lock",
            "bun.lockb",
            "poetry.lock",
            "uv.lock",
            "pdm.lock",
            "Pipfile.lock",
            "Pipfile",
            "requirements*.txt",
            "constraints*.txt",
            "requirements*.in",
            "constraints*.in",
            "**/requirements/**",
            "go.mod",
            "go.sum",
            "Cargo.lock",
            "Cargo.toml",
            "Gemfile.lock",
            "Gemfile",
            "composer.lock",
            "composer.json",
            "pnpm-workspace.yaml",
            "go.work",
            "go.work.sum",
        ),
    ),
    (
        BUILD_CONFIG_REASON,
        (
            "pyproject.toml",
            "setup.py",
            "setup.cfg",
            "package.json",
            "tsconfig*.json",
            "jest.config.*",
            "vitest.config.*",
            "vite.config.*",
            "pytest.toml",
            ".pytest.toml",
            "pytest.ini",
            "tox.ini",
            "noxfile.py",
            "Makefile",
            "CMakeLists.txt",
            "build.gradle*",
            "settings.gradle*",
            "pom.xml",
            "Dockerfile*",
            "docker-compose*.y*ml",
        ),
    ),
    (
        "runtime or package manager configuration can change any test",
        (
            ".nvmrc",
            ".node-version",
            ".npmrc",
            ".yarnrc",
            ".yarnrc.yml",
            ".python-version",
            ".tool-versions",
        ),
    ),
    (SHARED_TEST_DATA_REASON, ("**/testdata/**", "**/fixtures/**")),
    (
        "CI configuration changed",
        (
            ".github/workflows/**",
            ".gitlab-ci.yml",
            "**/.gitlab-ci.yml",
            ".gitlab/**",
            ".circleci/**",
            "Jenkinsfile*",
            "azure-pipelines*.y*ml",
            ".azure-pipelines/**",
            ".buildkite/**",
            "bitbucket-pipelines.yml",
            ".travis.yml",
            ".drone.y*ml",
            ".woodpecker/**",
            ".woodpecker.y*ml",
            "appveyor.y*ml",
            ".teamcity/**",
        ),
    ),
    ("Repowise's configuration changed", (".repowise/config.yaml",)),
)

_DEFAULT_SPECS = tuple(
    (why, pathspec.PathSpec.from_lines("gitwildmatch", patterns))
    for why, patterns in _FULL_RUN_GROUPS
)
# A data file in a test-data tree (``tests/fixtures/app/package.json``) is read
# by tests, never by this repo's build, so the test-data rule decides it before
# the manifest rules. Code there keeps the first group it matches.
_DATA_FIRST_SPECS = tuple(sorted(_DEFAULT_SPECS, key=lambda s: s[0] != SHARED_TEST_DATA_REASON))
# The groups a Python module's name can match (``setup.py``, ``noxfile.py``):
# those count only at a project root (:func:`is_ordinary_module`).
_PROJECT_ROOT_GROUPS = frozenset({DEPENDENCIES_REASON, BUILD_CONFIG_REASON})

# Documentation only: ``docs/`` and root-level project meta. A doc or image
# anywhere else may be package data a test reads, so it is not skipped.
_DOCS_SPEC = pathspec.PathSpec.from_lines("gitwildmatch", ["/docs/**"])
_ROOT_META = (
    "readme",
    "changelog",
    "changes",
    "history",
    "license",
    "licence",
    "copying",
    "notice",
    "authors",
    "contributors",
    "contributing",
    "code_of_conduct",
    "security",
)
# A root file only reads as project meta with no extension or a prose one:
# ``history.json`` or ``changes.yaml`` is data a test may load.
_DOC_SUFFIXES = DOC_EXTENSIONS | {"", ".markdown"}


@dataclass(frozen=True)
class TestSelectionConfig:
    """``tests.full_run_on`` and ``tests.always_run`` from ``.repowise/config.yaml``."""

    __test__ = False  # not a pytest class, whatever its name says

    full_run_on: tuple[str, ...] = ()
    always_run: tuple[str, ...] = ()

    @classmethod
    def from_repo_config(cls, raw: Mapping[str, Any]) -> TestSelectionConfig:
        """Parse the ``tests`` block; raises ``ValueError`` naming what is wrong.

        A misspelt key is refused rather than ignored: a full-run trigger that
        silently stops applying would skip tests the change needs.
        """
        block = raw.get("tests")
        if block is None:
            return cls()
        if not isinstance(block, Mapping):
            raise ValueError(f"tests must be a mapping, got {type(block).__name__}.")
        unknown = sorted(set(block) - {"full_run_on", "always_run"})
        if unknown:
            raise ValueError(
                f"tests.{unknown[0]} is not a setting; use tests.full_run_on or tests.always_run."
            )
        return cls(
            full_run_on=_string_list(block, "full_run_on"),
            always_run=_string_list(block, "always_run"),
        )


def _string_list(block: Mapping[str, Any], key: str) -> tuple[str, ...]:
    value = block.get(key)
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
        raise ValueError(f"tests.{key} must be a list of non-empty strings, got {value!r}.")
    return tuple(v.strip() for v in value)


@dataclass(frozen=True)
class Selection:
    """What to run for a change, and why.

    ``tests`` are what a runner that takes test ids (pytest) is given: covering
    test ids where coverage named them, else whole test files. ``test_files``
    are the files behind them, for runners that take files. ``packages`` are
    the directories of changed Go files that hold tests of their own. ``basis``
    names, per changed or deleted file, what decided it: ``full-run``,
    ``no-tests-needed``, ``deleted-test``, ``test-tree``, ``test-package``,
    ``conftest``, ``helper-importers``, ``coverage``,
    ``changed-test``, ``call-graph``, ``import-graph``, ``package-init`` (a test
    importing a module under a package whose ``__init__.py`` reaches the change),
    ``conftest-fixture``
    (a test using a conftest fixture that reaches the change),
    ``conftest-import-check`` (one test that loads a conftest the change reaches
    only through its imports), ``conftest-broadcast`` (a test only a conftest
    keeping every test under it reaches), ``filename-pattern``, ``unknown``, ``none`` when
    nothing was asked (no index), or a scope's ``ecosystem``,
    ``package-importers``, ``named-by``, ``fixture-readers`` or ``owner-package``.
    ``why`` says, per selected test file, what put it in: the changed file and evidence that
    reached it, or the reason it runs with every subset. ``known_tests`` are
    the checkout's runnable test files (empty when not read), so a selection
    can say how much of the suite it is. ``broadcast`` maps each selected test
    file that runs only because a ``conftest.py`` or test-package
    ``__init__.py`` on a route to a changed file stands for every test under
    it to that file: they run, but a count of what the change reaches leaves
    them out. ``import_closure`` does the same for each test the change reaches
    only through imports, mapped to its hops (:data:`IMPORT_CLOSURE_HOPS`).
    """

    run_all: bool
    reasons: tuple[str, ...]
    tests: tuple[str, ...] = ()
    test_files: tuple[str, ...] = ()
    packages: tuple[str, ...] = ()
    always_run: tuple[str, ...] = ()
    skipped_files: tuple[str, ...] = ()
    basis: Mapping[str, str] = field(default_factory=dict)
    why: Mapping[str, str] = field(default_factory=dict)
    known_tests: tuple[str, ...] = ()
    broadcast: Mapping[str, str] = field(default_factory=dict)
    import_closure: Mapping[str, int] = field(default_factory=dict)

    def reached_tests(self) -> list[str]:
        """:attr:`tests` without those counted apart, in order."""
        return [t for t in self.tests if not self.counted_apart(t)]

    def counted_apart(self, test: str) -> bool:
        """Whether *test* (a file or node id) is in :attr:`broadcast` or :attr:`import_closure`."""
        path = test.split("::", 1)[0]
        return path in self.broadcast or path in self.import_closure

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_all": self.run_all,
            "reasons": list(self.reasons),
            "tests": list(self.tests),
            "test_files": list(self.test_files),
            "packages": list(self.packages),
            "always_run": list(self.always_run),
            "skipped_files": list(self.skipped_files),
            "basis": dict(self.basis),
            "why": dict(self.why),
            "broadcast": dict(self.broadcast),
            "import_closure": dict(self.import_closure),
        }


def is_documentation(path: str) -> bool:
    """``docs/**`` or a root-level README, CHANGELOG, LICENSE and the like.

    Never code: a ``docs/conf.py``, an example a test imports, or a root
    ``history.py`` is a module like any other, so the graph decides it.
    """
    if is_code_file(path):
        return False
    if _DOCS_SPEC.match_file(path):
        return True
    p = PurePosixPath(path)
    return (
        len(p.parts) == 1
        and p.suffix.lower() in _DOC_SUFFIXES
        and p.name.lower().startswith(_ROOT_META)
    )


def is_scan_source(path: str) -> bool:
    """Code or pytest config: the files :func:`doc_readers` and :func:`plugin_loader` read."""
    name = PurePosixPath(path).name
    return is_code_file(path) or name in PYTEST_CONFIG_NAMES


def doc_readers(docs: Collection[str], sources: Iterable[tuple[str, str]]) -> dict[str, str]:
    """``{doc: a file naming it}`` for each of *docs* some code or config names."""
    return {doc: names[0] for doc, names in file_namers(docs, sources).items()}


def file_namers(
    files: Collection[str],
    sources: Iterable[tuple[str, str]],
    exact: Callable[[str], bool] | None = None,
) -> dict[str, list[str]]:
    """``{file: the code naming it}`` for each of *files* some code or config names.

    Code that reads a file names it (``ROOT / "README.md"``), and a
    ``--doctest-glob`` turns every doc into a test, so the config declaring
    one names each doc (first). One case-insensitive substring test per
    distinct file name and source. A file *exact* accepts is named only by a mention whose written
    path can mean it (:mod:`~.namer_paths`); any other is
    named by its name alone, since another asset may include it (a stylesheet
    ``@import``) where no code names its directory. A Go ``//go:embed``
    names each matching file relative to that source. Every namer is listed: a
    caller decides what too many means. Ceiling: code that globs a directory
    names no file, except a Go embed pattern.
    """
    by_name: dict[str, list[str]] = {}
    for f in files:
        by_name.setdefault(PurePosixPath(f).name, []).append(f)
    docs = [f for f in files if PurePosixPath(f).suffix.lower() in _DOC_SUFFIXES]
    out: dict[str, list[str]] = {}
    for path, text in sources:
        # Config only for the glob, code only for names: pyproject's
        # ``readme = "README.md"`` is packaging, not a test.
        if not is_code_file(path):
            if "doctest-glob" in text:
                for doc in docs:
                    out.setdefault(doc, []).insert(0, path)
            continue
        for f in _named_in(text, path, by_name, exact):
            out.setdefault(f, []).append(path)
    # Sources arrive in set order (#3297): configs first, then code, each by path.
    return {f: sorted(n, key=lambda p: (is_code_file(p), p)) for f, n in out.items() if n}


def _named_in(
    text: str,
    path: str,
    by_name: Mapping[str, list[str]],
    exact: Callable[[str], bool] | None,
) -> list[str]:
    """The files of *by_name* that *path*'s *text* names (see :func:`file_namers`).

    The text is scanned once per name held, whatever the number of files of
    that name. A mention in a comment or docstring names nothing: a widely
    imported module citing a doc there would read as its reader and select
    every test reaching it. A Go ``//go:embed`` is a compiler directive, not
    an ordinary comment, and names the files it compiles. Ceiling: a path
    read only through a docstring (a doctest) is missed.
    """
    from .fixture_readers import code_text
    from .namer_paths import any_may_mean, mentions

    embed = path.endswith(".go") and "//go:embed" in text
    folded = text.lower()
    if not embed and not any(name.lower() in folded for name in by_name):
        return []  # most sources hold no name: skip the comment strip
    original = text
    text = code_text(path, text)
    folded = text.lower()
    test_code = is_test_related_path(path)
    out: list[str] = []
    for name, same in by_name.items():
        if name.lower() not in folded:
            continue
        written = mentions(text, name) if exact and any(exact(f) for f in same) else []
        docs = [f for f in same if _filed_doc(f)]
        local = mentions(_URL.sub("", text), name) if docs and test_code else []
        for f in same:
            if f == path:
                continue
            if f in docs:
                if _names_doc(text, local, f) if test_code else _reaches_doc(text, path, f):
                    out.append(f)
            elif not (exact and exact(f)) or any_may_mean(written, f):
                out.append(f)
    if embed:
        seen = set(out)
        for same in by_name.values():
            for f in same:
                if f == path or f in seen:
                    continue
                if _go_embed_reaches(original, path, f):
                    out.append(f)
                    seen.add(f)
    return out


# A link to a hosted copy (``https://github.com/o/r/blob/main/docs/CI.md``) reads no file.
_URL = re.compile(r"\b[a-z][a-z0-9+.-]*://[^\s'\"`<>()]*", re.IGNORECASE)


def _filed_doc(path: str) -> bool:
    """Documentation below the root (``docs/**``), named only by its path.

    Test code names it per :func:`_names_doc`, production code per
    :func:`_reaches_doc`.
    """
    return "/" in path and is_documentation(path)


# A path written relative to the file holding it: ``"../docs/guide.md"``.
_SOURCE_RELATIVE = re.compile(r"(?<![\w./-])\.\.?/[\w./-]+")


def _reaches_doc(text: str, path: str, doc: str) -> bool:
    """Whether production code *text* at *path* names *doc* by a path relative to itself.

    Only such a path is this checkout's file for certain
    (``include_str!("../docs/guide.md")``). A root-relative
    ``"docs/README.md"`` is as often the analysed or served repository's
    file, and the tests reaching such a reader are most of the suite. Ceiling:
    code reading its own repository's doc by a root-relative path at run time
    runs no test for the doc; a test naming the doc does. A Go ``//go:embed``
    is decided on the unstripped source (:func:`_go_embed_reaches`).
    """
    base = posixpath.dirname(path)
    return any(
        posixpath.normpath(posixpath.join(base, m.group())) == doc
        for m in _SOURCE_RELATIVE.finditer(_URL.sub("", text))
    )


_GO_EMBED = "//go:embed"


def _go_embed_reaches(text: str, path: str, target: str) -> bool:
    """Whether a ``//go:embed`` in *text* at *path* compiles *target*.

    Patterns are relative to the Go source's directory. A glob or a directory
    pattern names each matching file under that directory; a path with ``.`` or
    ``..`` elements, or a leading slash, is not a valid embed and names nothing.
    """
    rel = _embed_rel(path, target)
    if rel is None:
        return False
    return any(_embed_match(pattern, rel) for pattern in _go_embed_patterns(text))


def _embed_rel(source: str, target: str) -> str | None:
    """*target* relative to *source*'s directory, or ``None`` when it is not under it."""
    base = posixpath.dirname(source)
    if not base:
        return target
    prefix = f"{base}/"
    if not target.startswith(prefix):
        return None
    return target[len(prefix) :]


def _embed_match(pattern: str, rel: str) -> bool:
    """Whether one embed *pattern* names the source-relative path *rel*."""
    if pattern.startswith("all:"):
        pattern = pattern[4:]
    if not pattern or pattern.startswith("/") or _embed_dot_path(pattern):
        return False
    pattern = pattern.rstrip("/")
    if rel == pattern or rel.startswith(f"{pattern}/"):
        return True
    return _embed_glob(pattern, rel)


def _embed_dot_path(pattern: str) -> bool:
    """Whether *pattern* has a ``.`` or ``..`` element, which ``//go:embed`` rejects."""
    return any(part in (".", "..") for part in pattern.split("/"))


def _embed_glob(pattern: str, name: str) -> bool:
    """Go ``path.Match``: ``*`` does not cross ``/``."""
    if not any(c in pattern for c in "*?["):
        return False
    p_parts, n_parts = pattern.split("/"), name.split("/")
    if len(p_parts) != len(n_parts):
        return False
    return all(fnmatch.fnmatchcase(n, p) for p, n in zip(p_parts, n_parts, strict=True))


def _go_embed_patterns(text: str) -> list[str]:
    """Glob patterns named by real ``//go:embed`` directives in Go *text*.

    A directive is ``//go:embed`` at the start of a line (leading whitespace
    allowed), not an ordinary comment, and not inside a string or block comment.
    """
    out: list[str] = []
    i, n = 0, len(text)
    only_ws = True
    while i < n:
        ch = text[i]
        if ch == "\n":
            only_ws = True
            i += 1
            continue
        if ch == "\r":
            i += 1
            continue
        if only_ws and ch in " \t":
            i += 1
            continue
        if only_ws and text.startswith(_GO_EMBED, i):
            after = i + len(_GO_EMBED)
            nxt = text[after : after + 1]
            if nxt in ("", " ", "\t", "\n", "\r"):
                eol = text.find("\n", after)
                args = text[after:] if eol < 0 else text[after:eol]
                out.extend(_parse_go_embed_args(args))
                i = n if eol < 0 else eol
                continue
        only_ws = False
        if text.startswith("//", i):
            eol = text.find("\n", i)
            i = n if eol < 0 else eol
            continue
        if text.startswith("/*", i):
            stop = text.find("*/", i + 2)
            i = n if stop < 0 else stop + 2
            continue
        if ch == '"':
            i = _go_quoted_end(text, i + 1, '"')
            continue
        if ch == "'":
            i = _go_quoted_end(text, i + 1, "'")
            continue
        if ch == "`":
            stop = text.find("`", i + 1)
            i = n if stop < 0 else stop + 1
            continue
        i += 1
    return out


def _go_quoted_end(text: str, start: int, quote: str) -> int:
    """Offset just past the closing *quote* of an interpreted Go string or rune."""
    i, n = start, len(text)
    while i < n:
        ch = text[i]
        if ch == "\\":
            i += 2
            continue
        if ch == quote:
            return i + 1
        if ch == "\n":
            return i
        i += 1
    return n


def _parse_go_embed_args(args: str) -> list[str]:
    """Space-separated embed patterns, including double-quoted and raw-quoted paths."""
    import ast

    args = args.strip(" \t\r")
    out: list[str] = []
    while args:
        args = args.lstrip(" \t")
        if not args:
            break
        if args[0] == "`":
            end = args.find("`", 1)
            if end < 0:
                break
            out.append(args[1:end])
            args = args[end + 1 :]
        elif args[0] == '"':
            i = 1
            while i < len(args):
                if args[i] == "\\":
                    i += 2
                    continue
                if args[i] == '"':
                    break
                i += 1
            else:
                break
            try:
                parsed = ast.literal_eval(args[: i + 1])
            except (ValueError, SyntaxError):
                break
            if not isinstance(parsed, str):
                break
            out.append(parsed)
            args = args[i + 1 :]
        else:
            i = 0
            while i < len(args) and args[i] not in " \t":
                i += 1
            out.append(args[:i])
            args = args[i:]
        if args and args[0] not in " \t":
            break
    return out


def _names_doc(text: str, written: list[str | None], doc: str) -> bool:
    """Whether test code *text* names *doc* by a path that can mean it, not by its name alone.

    *written* are the mentions outside URLs. A doc's name is shared with the
    files a fixture tree names (``"README.md"``, ``"index.md"``), so a bare
    name is another file, unless each directory of *doc* is also written as a
    path part (``ROOT / "docs" / "README.md"``).
    """
    from .namer_paths import any_may_mean

    if any_may_mean([w for w in written if w is not None], doc):
        return True
    return None in written and all(
        re.search(rf"[\"'/]{re.escape(part)}[\"'/]", text, re.IGNORECASE)
        for part in PurePosixPath(doc).parent.parts
    )


def plugin_loader(
    sources: Iterable[tuple[str, str]], files: Collection[str] | None = None
) -> str | None:
    """The first conftest or pytest config that loads a plugin module by name.

    Such a plugin's fixtures reach tests that never import it, so while one is
    declared, a test helper's importers are not all of its users. Given the
    repository's *files*, only a plugin that may be one of them counts
    (:mod:`.plugin_loaders`): an installed package or a pytest builtin is no
    test helper here. A declaration whose names cannot be read always counts.
    """
    from .plugin_loaders import loads_local, local_module_check

    local = local_module_check(files or ())
    for path, text in sources:
        name = PurePosixPath(path).name
        pytest_file = name == "conftest.py" or name in PYTEST_CONFIG_NAMES
        if pytest_file and loads_local(path, text, local):
            return path
    return None


NO_TESTS_NEEDED = "no-tests-needed"
#: Why an untracked code file with no content needs no tests.
EMPTY_NEW_FILE = "a new file with no content holds no code"
PACKAGE_INIT_REASON = "every import of the package runs it, and those are not all tracked"


# Path predicates the selection asks hundreds of thousands of times on a large
# change (once per test per changed file); each is pure in the path.
_PATH_MEMO = 1 << 16


@functools.lru_cache(maxsize=_PATH_MEMO)
def scope_kind(path: str) -> str | None:
    """``test-package`` or ``conftest`` for a file every test under its directory runs.

    A test tree's ``__init__.py`` runs for each module in the package, and
    pytest loads a ``conftest.py`` for each test at or below its directory, so
    those tests are exactly its users.
    """
    name = path.rpartition("/")[2]
    if name == "conftest.py":
        return "conftest"
    if name == "__init__.py" and is_test_related_path(path):
        return "test-package"
    return None


def is_test_helper(path: str) -> bool:
    """Code in a test tree that is neither a test nor a directory-scoped file."""
    return (
        is_code_file(path)
        and is_test_related_path(path)
        and not is_runnable_test(path)
        and scope_kind(path) is None
    )


def is_runnable_test(
    path: str,
    roots: PytestRoots | None = None,
    phpunit_roots: PhpunitRoots | None = None,
    *,
    is_test: bool | None = None,
) -> bool:
    """A test-shaped file name with an extension a runner collects tests from.

    With *roots*, a Python file pytest's config leaves out of collection
    (``core/test_paths.py``) is not one: the same rule that stamps ``is_test``.
    With *phpunit_roots*, a PHP file PHPUnit leaves out of collection is not runnable.
    *is_test* is the stored flag when the caller has it: a file ingestion did
    not classify as a test is not runnable whatever its name. Test support
    (``conftest.py``, fixtures, helpers) never is.
    """
    if _dot_test(path):
        return is_test is True
    return (
        is_test is not False
        and _runnable_name(path)
        and (roots is None or is_test_path(path, roots=roots))
        and (phpunit_roots is None or is_test_path(path, phpunit_roots=phpunit_roots))
    )


@functools.lru_cache(maxsize=_PATH_MEMO)
def _dot_test(path: str) -> bool:
    return PurePosixPath(path).suffix.lower() == ".test"


@functools.lru_cache(maxsize=_PATH_MEMO)
def _runnable_name(path: str) -> bool:
    p = PurePosixPath(path)
    suffix = p.suffix.lower()
    return (
        suffix in TEST_CODE_SUFFIXES
        and suffix not in HEADER_SUFFIXES
        and not is_test_support_module(path)
        and is_test_path(p.name)
    )


@functools.lru_cache(maxsize=8)
def full_run_on_spec(patterns: tuple[str, ...]) -> pathspec.PathSpec:
    """``tests.full_run_on`` compiled once per pattern list, not once per path."""
    return pathspec.PathSpec.from_lines("gitwildmatch", patterns)


def project_dirs(tracked: Iterable[str]) -> frozenset[str]:
    """The repository root and each directory holding a package manifest no module can be.

    The directories where a file named like a module counts as build config
    (:func:`is_ordinary_module`). Manifest roles are the language registry's;
    a module-named one (``setup.py``) is left out, or it would vouch for itself.
    """
    dirs = {
        str(PurePosixPath(p).parent)
        for p in tracked
        if _LANG_REGISTRY.is_package_manifest(p) and not _module_named(p)
    }
    return frozenset({".", *dirs})


def _module_named(path: str) -> bool:
    p = PurePosixPath(path)
    return p.suffix in PYTHON_SUFFIXES and p.stem.isidentifier()


def is_ordinary_module(path: str, project_dirs: Collection[str] | None) -> bool:
    """Whether *path*, though named like a build file, is a plain module where it sits.

    Python imports any file whose name is an identifier, so a ``setup.py`` or
    ``noxfile.py`` inside a package (``core/evidence/setup.py``) is a module
    like any other: packaging and nox read them only at a project root, one of
    *project_dirs* (:func:`project_dirs`). With *project_dirs* unknown
    (``None``) the name decides, which runs everything. A real nested
    ``setup.py`` with no other manifest beside it is selected as code, and
    code no test is known to reach still runs everything.
    """
    return (
        project_dirs is not None
        and _module_named(path)
        and str(PurePosixPath(path).parent) not in project_dirs
    )


def full_run_reason(
    path: str, extra: Iterable[str] = (), project_dirs: Collection[str] | None = None
) -> str | None:
    """Why a change to *path* can change any test, or ``None``.

    *project_dirs* (:func:`project_dirs`) tell a build file from a module of
    the same name (:func:`is_ordinary_module`).
    """
    specs = list(_DEFAULT_SPECS if is_code_file(path) else _DATA_FIRST_SPECS)
    if extra := tuple(extra):
        specs.append(("it matches tests.full_run_on", full_run_on_spec(extra)))
    module = is_ordinary_module(path, project_dirs)
    for why, spec in specs:
        if module and why in _PROJECT_ROOT_GROUPS:
            continue
        if spec.match_file(path):
            return why
    if PurePosixPath(path).name == "__init__.py" and not is_test_related_path(path):
        return PACKAGE_INIT_REASON
    # Stories and previews are test material, but are not shared runner helpers.
    if is_test_support_path(path) and scope_kind(path) is None and not is_storybook_path(path):
        return "a shared test helper can change any test"
    return None


@dataclass(frozen=True)
class SelectionInput:
    """Everything :func:`select_tests` decides from.

    *changed* are the paths present after the change, *deleted* those it
    removed, *label* names the change; *tiers* is ``impacted-tests``' result
    (``covered``, ``inferred``, ``unknown``, ``helper_importers``, and
    ``matched_by_file``: changed files whose covering tests the per-test map
    could only match by file). *map_truncated* is true when the per-test map holds as many rows as
    the store keeps. *index_gap* lists the files that changed
    between the indexed commit and the change, ``None`` when that cannot be
    told; *index_problem* says why the index's own commit cannot be trusted.
    *graph_error* names a graph read that failed. *missing* are test files the
    tiers name that the checkout does not have; *go_test_dirs* the directories
    holding ``_test.go`` files; *known_tests* every runnable test in the
    checkout, which a test package's ``__init__.py`` or a ``conftest.py``
    expands to. *doc_readers* maps a changed doc to a file naming it
    (:func:`doc_readers`); *plugin_loader* is a file loading pytest plugins by
    name (:func:`plugin_loader`); *unplaced_tests* are tests the graph cannot
    see into (not indexed, or with no resolved edge), and *always_run_tests*
    maps each test the indexer found reaching code outside its imports (a tree
    walk, a child process, a Spring application context) to why; every subset
    runs both.
    """

    changed: Collection[str]
    deleted: Collection[str]
    tiers: Mapping[str, Any]
    config: TestSelectionConfig = field(default_factory=TestSelectionConfig)
    index_available: bool = True
    label: str = "the base"
    map_truncated: bool = False
    index_gap: Collection[str] | None = ()
    index_problem: str | None = None
    graph_error: str | None = None
    missing: Collection[str] = ()
    go_test_dirs: Collection[str] = ()
    known_tests: Collection[str] = ()
    doc_readers: Mapping[str, str] = field(default_factory=dict)
    plugin_loader: str | None = None
    unplaced_tests: Collection[str] = ()
    # :func:`plan_gap` for *index_gap*, with the targets whose rows *tiers* also
    # holds; None when the caller did not trace it, so any code there runs all.
    gap: GapPlan | None = None
    always_run_tests: Mapping[str, str] = field(default_factory=dict)
    # :func:`~.selection_scopes.trigger_scopes`' answer; *tiers* holds each route's rows.
    scopes: Mapping[str, Scope] = field(default_factory=dict)
    # :func:`project_dirs` of the checkout; None when unknown, so names decide.
    project_dirs: Collection[str] | None = None


@dataclass
class _Triage:
    """The changed paths sorted by what decides them, before any test is asked."""

    run_all: list[str] = field(default_factory=list)
    basis: dict[str, str] = field(default_factory=dict)
    skipped: list[str] = field(default_factory=list)
    code: list[str] = field(default_factory=list)


def select_tests(inp: SelectionInput) -> Selection:
    """Decide what a change must run (see the module docstring for the rules)."""
    deleted = set(inp.deleted)
    paths = sorted(set(inp.changed) | deleted)
    unneeded = [p for p in paths if p in inp.scopes and inp.scopes[p].needs_no_tests]
    scoped = [p for p in paths if p in inp.scopes and p not in unneeded]
    triage = _triage(
        [p for p in paths if p not in inp.scopes], inp.config, inp.doc_readers, inp.project_dirs
    )
    triage.skipped = sorted([*triage.skipped, *unneeded])
    triage.basis.update(dict.fromkeys(unneeded, NO_TESTS_NEEDED))
    run_all = [*_empty_change_reasons(paths, inp.label), *triage.run_all]
    walks = bool(triage.code) or any(inp.scopes[p].routes for p in scoped)
    run_all += _index_reasons(inp, has_code=walks)

    evidence = _Evidence.of(inp, deleted)
    per_file, file_reasons = _tests_per_file(triage.code, evidence)
    traced = bool(triage.code and inp.gap and inp.gap.targets)
    gap_tests, route_reasons, gap_why = (
        _gap_route_tests(inp.gap.targets, paths, evidence) if traced else ([], [], {})
    )
    in_scope, scope_reasons, scope_notes, scope_why = _scoped_tests(
        scoped, inp.scopes, evidence
    )
    run_all += scope_reasons
    if inp.index_available:
        run_all += file_reasons + route_reasons
    basis = {**triage.basis, **{path: per_file[path][1] for path in triage.code}}
    basis.update({path: inp.scopes[path].basis for path in scoped})

    # The graph cannot say what these tests reach, so they always run.
    always = _always_running(inp) if triage.code or scoped else {}
    tests, test_files = _runnable(
        [
            *(t for path in triage.code for t in per_file[path][0]),
            *gap_tests,
            *in_scope,
            *((t, t) for t in always),
        ]
    )
    gap_note = bool(triage.code and inp.gap and (inp.gap.targets or inp.gap.unreached))
    notes = _function_notes(triage.code, per_file, evidence) + _notes(
        inp, triage.skipped, always, gap_note
    )
    besides = {f for _, f in in_scope} | set(always)
    broadcast = _broadcast(evidence, test_files, besides)
    # A route through a file changed since the index was built may be shorter
    # than the index shows, so those tests stay in the headline.
    apart = besides | set(broadcast) | {f for _, f in gap_tests}
    closure = _import_closure(evidence, inp.tiers.get("test_hops") or {}, test_files, apart, paths)
    why = {**scope_why, **gap_why, **_why(triage.code, per_file, evidence), **always}
    why.update(
        (t, f"{path} changed ({scope} is on its route and stands for every test under it)")
        for t, (path, scope) in broadcast.items()
    )
    for t, hops in closure.items():
        if t in why:
            why[t] += f"; {IMPORT_CLOSURE_VIA}: {hops} hops away, no call path to it"
    return Selection(
        run_all=bool(run_all),
        reasons=tuple(run_all + evidence.notes + scope_notes + notes),
        tests=tests,
        test_files=test_files,
        packages=_go_packages(triage.code, deleted, inp.go_test_dirs),
        always_run=inp.config.always_run,
        skipped_files=tuple(triage.skipped),
        basis=basis,
        why=why,
        known_tests=tuple(inp.known_tests),
        broadcast={t: scope for t, (_, scope) in broadcast.items()},
        import_closure=closure,
    )


def _import_closure(
    ev: _Evidence,
    hops: Mapping[str, int],
    selected: Collection[str],
    also: Collection[str],
    changed: Collection[str],
) -> dict[str, int]:
    """``{test file: hops}`` for each selected test the change reaches only by a long
    import chain: no coverage, call path, changed test or name pairing, and more
    than :data:`IMPORT_CLOSURE_HOPS` file-dependency hops from a changed file.

    *hops* are the collection's fewest hops per test (call or import); a test
    it did not measure stays in the headline. *also* are tests already counted
    apart or selected by a rule.
    """
    vias: dict[str, set[str]] = {}
    for rows in ev.inferred.values():
        for test, via in rows:
            vias.setdefault(test, set()).add(via)
    covered = {f for refs in ev.covered.values() for _, f in refs}
    # A test importing a deleted file breaks on that import, however far the
    # graph puts it from the files still present.
    covered |= {t for p in ev.deleted for t, _ in ev.inferred.get(p, ())}
    paired = {name for p in changed for name in paired_test_names(p)}
    return {
        t: hops[t]
        for t in selected
        if hops.get(t, 0) > IMPORT_CLOSURE_HOPS
        and vias.get(t, {"none"}) <= _IMPORT_ONLY
        and t not in covered
        and t not in also
        and t not in changed
        and PurePosixPath(t).name not in paired
    }


def _broadcast(
    ev: _Evidence, selected: Collection[str], also: Collection[str]
) -> dict[str, tuple[str, str]]:
    """Selected test files only a scope file on a route put in, nothing else.

    *also* are the test files selected outside the per-file evidence (a
    scope's own tests, the tests every subset runs).
    """
    selected = set(selected)
    return {
        t: v
        for t, v in ev.broadcast.items()
        if t in selected and t not in ev.reached and t not in also
    }


_UNPLACED_REASON = "the graph has no edge from it into the repository's code"
_EVERY_SUBSET = "runs with every subset: "


def _function_notes(
    code: list[str], per_file: Mapping[str, tuple[list[_TestRef], str]], ev: _Evidence
) -> list[str]:
    """One line per changed file the tests covering its changed functions answer."""
    out = []
    for path in code:
        if path not in ev.functions and path not in ev.modules:
            continue
        files = {f for _, f in per_file[path][0] if f}
        if path in ev.functions:
            covering = files & {f for _, f in ev.covered.get(path, ())}
            line = (
                f"{path}: {len(covering)} test file(s) cover the changed function lines; every "
                "change in it sits inside function bodies, so measured tests that only import "
                "it are left out"
            )
        else:
            covering = files & ev.modules[path]
            line = (
                f"{path}: {len(covering)} test file(s) ran code reading a name its module-level "
                "change binds, or import one, so measured tests that did neither are left out"
            )
        if unmeasured := len(files - covering):
            line += f"; {unmeasured} test file(s) the map never ran still run for it"
        out.append(f"{line}.")
    return out


def _always_running(inp: SelectionInput) -> dict[str, str]:
    """``{test file: why it runs with every subset}``; a detected reason wins.

    A detected test the checkout no longer has is left out, like any test. With
    no test known by its name, there is no list to judge that by.
    """
    known = set(inp.known_tests)
    if not any(is_runnable_test(t, is_test=True) for t in known):
        known = set()
    out = {t: f"{_EVERY_SUBSET}{_UNPLACED_REASON}" for t in inp.unplaced_tests}
    for test, reason in sorted(inp.always_run_tests.items()):
        if not known or test in known:
            out[test] = f"{_EVERY_SUBSET}{reason}"
    return out


def _why(
    code: list[str], per_file: Mapping[str, tuple[list[_TestRef], str]], ev: _Evidence
) -> dict[str, str]:
    """``{test file: the first changed file that selected it, and the evidence}``.

    Only the first: a test several changed files reach names the first of them
    in sorted order.
    """
    out: dict[str, str] = {}
    for path in code:
        tests, basis = per_file[path]
        vias = {f: via for f, via in ev.inferred.get(path, ())}
        covered = {f for _, f in ev.covered.get(path, ())}
        by_coverage = FUNCTION_COVERAGE_VIA if path in ev.functions else "coverage"
        readers = ev.modules.get(path, frozenset())
        for _, test_file in tests:
            if test_file and test_file not in out:
                via = by_coverage if test_file in covered else vias.get(test_file, basis)
                via = MODULE_READERS_VIA if test_file in readers else via
                out[test_file] = f"{path} changed ({_VIA_WHY.get(via, via)})"
    return out


#: The via of a test that runs only because a conftest on the route keeps every
#: test under it (``conftest_routes``): selected, not reached by the change.
BROADCAST_VIA = "conftest-broadcast"
#: The via of a test that imports a module under a package whose ``__init__.py``
#: reaches the change: Python runs that file first (``ImportGraph.with_package_inits``).
PACKAGE_INIT_VIA = "package-init"

# Past this many hops, a test the change reaches only through imports is counted
# apart from the headline; it still runs (an import error breaks it, though
# nothing it calls runs the change). 1 keeps direct importers in the headline.
# Measured on this repository (headline without the conftest broadcast, at
# N=1 / 2 / 3 / off): a hub module 308 / 500 / 1586 / 1600; four leaf changes
# 53-63 / 59-74 / 123-191 / 130-1574. Most of the suite sits 3 hops from a
# hub, so 3 barely narrows it. Ceiling: a call path deeper than the call walk reads as
# imports only; a per-test coverage map is the upgrade.
IMPORT_CLOSURE_HOPS = 1
#: How :attr:`Selection.why` names a test counted apart by :data:`IMPORT_CLOSURE_HOPS`.
IMPORT_CLOSURE_VIA = "import-closure"
# The vias that put a test in by imports alone (a conftest broadcast included).
_IMPORT_ONLY = frozenset({"import-graph", PACKAGE_INIT_VIA, BROADCAST_VIA})

#: How :attr:`Selection.why` names a test that covers a changed function's body,
#: in a file whose every change sits inside function bodies (``function_hunks``).
FUNCTION_COVERAGE_VIA = "function-coverage"
#: How :attr:`Selection.why` names a test that ran code reading a name a module-level
#: change binds, or imports one (``module_hunks``).
MODULE_READERS_VIA = "module-readers"

# The vias a conftest route adds (``conftest_routes``), spelled out.
_VIA_WHY = {
    FUNCTION_COVERAGE_VIA: f"{FUNCTION_COVERAGE_VIA}: it covers the changed function lines",
    MODULE_READERS_VIA: (
        f"{MODULE_READERS_VIA}: it ran code reading a name the module-level change binds, "
        "or imports one"
    ),
    BROADCAST_VIA: (
        f"{BROADCAST_VIA}: a conftest above it is on the route and keeps every test under it"
    ),
    "conftest-fixture": (
        "conftest-fixture: it asks for a conftest fixture whose code runs into the change"
    ),
    "conftest-import-check": (
        "conftest-import-check: the change reaches a conftest above it only through the "
        "conftest's imports, and this test is that conftest's import check"
    ),
    PACKAGE_INIT_VIA: (
        f"{PACKAGE_INIT_VIA}: it imports a module under a package whose __init__.py, "
        "which Python runs first, reaches the change"
    ),
}


def selected_by_change(selection: Selection, test: str) -> bool:
    """Whether a changed file (not a rule) put *test* in the selection."""
    why = selection.why.get(test.split("::", 1)[0])
    return bool(why) and not why.startswith(_EVERY_SUBSET)


def explain_test(selection: Selection, test: str) -> tuple[bool, list[str]]:
    """Whether *test* (a file or node id) runs for this selection, and why, in plain lines."""
    test_file = test.split("::", 1)[0]
    if selection.run_all:
        return True, ["Every test runs:", *selection.reasons]
    if why := selection.why.get(test_file):
        return True, [f"Selected: {why}."]
    if test in selection.always_run or test_file in selection.always_run:
        return True, ["Selected: it is listed in tests.always_run."]
    return False, [
        "Not selected: no changed file reaches it through coverage, the call graph or "
        "the import graph, and it is not a test that runs with every subset."
    ]


def _triage(
    paths: list[str],
    config: TestSelectionConfig,
    doc_readers: Mapping[str, str],
    project_dirs: Collection[str] | None = None,
) -> _Triage:
    """Full-run triggers, documentation and test-tree data first; code for the tiers."""
    out = _Triage()
    for path in paths:
        if why := full_run_reason(path, config.full_run_on, project_dirs):
            out.run_all.append(f"{path} changed: {why}.")
            out.basis[path] = "full-run"
        elif is_documentation(path) and (reader := doc_readers.get(path)):
            out.run_all.append(
                f"{path} is named by {reader}, so a test may read it; the tests "
                "that do are not tracked."
            )
            out.basis[path] = "full-run"
        elif is_documentation(path):
            out.skipped.append(path)
            out.basis[path] = NO_TESTS_NEEDED
        elif is_test_related_path(path) and not is_code_file(path):
            out.run_all.append(
                f"{path} is in a test tree but is not code (data, a snapshot or a "
                "golden file); the tests that read it are not tracked."
            )
            out.basis[path] = "test-tree"
        else:
            out.code.append(path)
    return out


def _scoped_tests(
    scoped: list[str], scopes: Mapping[str, Scope], ev: _Evidence
) -> tuple[list[_TestRef], list[str], list[str], dict[str, str]]:
    """Each scoped file's tests, the run-all reasons found, a note per file, and ``why``.

    A route shared by several files (one namer, one package) is decided once.
    """
    routes: dict[str, tuple[list[_TestRef], list[str]]] = {}
    tests: list[_TestRef] = []
    reasons: dict[str, None] = {}
    notes: list[str] = []
    why_run: dict[str, str] = {}
    for path in scoped:
        scope = scopes[path]
        if scope.run_all:
            reasons[f"{path} changed: {scope.run_all}."] = None
            continue
        mine = [(t, t) for t in _scope_tests(scope, ev)]
        before = len(reasons)
        for route in scope.routes:
            if route not in routes:
                found, _, why = _file_tests(route, ev, route_only=True)
                routes[route] = (found, why)
            found, why = routes[route]
            mine += found
            reasons.update(dict.fromkeys(f"{path} changed; {r}" for r in why))
            if route in scope.namers and not (ev.vouched(found) or why):
                reasons[f"{path} is named by {route}, and no test is known to reach it."] = None
        if not ev.vouched(mine) and len(reasons) == before:
            reasons[f"{path} changed: {scope.why}, and no such test is known."] = None
        tests += mine
        files = {f for _, f in mine if f}
        for f in sorted(files - set(why_run)):
            why_run[f] = f"{path} changed ({scope.basis}: {scope.why})"
        notes.append(f"{path} changed: {scope.why}; {len(files)} test file(s) run for it.")
    if len(notes) > _MAX_SCOPE_NOTES:
        more = len(notes) - _MAX_SCOPE_NOTES
        notes = [*notes[:_MAX_SCOPE_NOTES], f"{more} more changed file(s) run a scoped set."]
    return tests, list(reasons), notes, why_run


_MAX_SCOPE_NOTES = 5


def _scope_tests(scope: Scope, ev: _Evidence) -> list[str]:
    """Known tests under *scope*'s root in its suffixes; a test this change deletes is gone."""
    if scope.root is None:
        return []
    return [
        t
        for t in _known_under(ev, {scope.root})
        if (not scope.suffixes or t.lower().endswith(scope.suffixes)) and t not in ev.deleted
    ]


def _empty_change_reasons(paths: list[str], label: str) -> list[str]:
    return [] if paths else [f"No change against {label}; nothing to select from."]


def _index_reasons(inp: SelectionInput, *, has_code: bool) -> list[str]:
    """Why the index cannot vouch for the tiers; nothing to say without code."""
    if not has_code:
        return []
    if not inp.index_available:
        return [
            "No index: nothing records which tests reach the changed code "
            "(run `repowise init`, or restore a cached .repowise directory)."
        ]
    out = [inp.index_problem] if inp.index_problem else _gap_reasons(inp)
    if inp.graph_error:
        out.append(
            f"The graph could not be read ({inp.graph_error}), so the tests reaching "
            "the changed files are unknown."
        )
    if inp.map_truncated:
        out.append(
            "The per-test map is at its stored row cap, so some tests' coverage "
            "was dropped when it was ingested."
        )
    return out


def _notes(
    inp: SelectionInput, skipped: list[str], always: Mapping[str, str], gap_note: bool
) -> list[str]:
    """Reasons that explain the selection without forcing a full run."""
    out = []
    if gap_note and inp.gap:
        out.append(_gap_note(len(inp.gap.rewired), len(inp.gap.unreached)))
    if always:
        detected = sorted(t for t in always if t in inp.always_run_tests)
        unseen = len(always) - len(detected)
        if unseen:
            example = sorted(t for t in always if t not in inp.always_run_tests)[0]
            out.append(
                f"{unseen} test file(s) the graph cannot see into run with every selection "
                f"(e.g. {example})."
            )
        if detected:
            out.append(
                f"{len(detected)} test file(s) that reach code outside their imports run "
                f"with every selection (e.g. {detected[0]}: "
                f"{inp.always_run_tests[detected[0]]})."
            )
    if by_file := inp.tiers.get("matched_by_file"):
        out.append(
            f"The per-test map was measured at another commit, so covering tests of "
            f"{len(by_file)} changed file(s) are matched by file, not by changed line "
            f"(e.g. {by_file[0]})."
        )
    out.extend(_skipped_notes(inp, skipped))
    # How each conftest on a route was decided (``conftest_routes``).
    out.extend(inp.tiers.get("conftest_notes") or ())
    return out


def _gap_note(rewired: int, unreached: int) -> str:
    if not unreached:
        return (
            f"The index predates {rewired} changed file(s) outside this change; "
            "the tests reaching them run too."
        )
    moved = f"The index predates {rewired + unreached} changed file(s) outside this change"
    if not rewired:
        return f"{moved}; none of their new imports or strings leads to it."
    return f"{moved}; the tests reaching the {rewired} that may now lead to it run too."


def _skipped_notes(inp: SelectionInput, skipped: list[str]) -> list[str]:
    """Why the files needing no tests need none: documentation, or new and empty."""
    empty = [p for p in skipped if p in inp.scopes and inp.scopes[p].why == EMPTY_NEW_FILE]
    out = []
    if docs := len(skipped) - len(empty):
        out.append(f"{docs} changed file(s) are documentation: no tests needed.")
    if empty:
        out.append(f"{len(empty)} changed file(s) are new and empty: no tests needed.")
    return out


def _go_packages(
    code: list[str], deleted: set[str], go_test_dirs: Collection[str]
) -> tuple[str, ...]:
    """Directories of changed Go files that hold same-package tests."""
    dirs = {
        str(PurePosixPath(p).parent)
        for p in code
        if p.endswith(".go") and not p.endswith("_test.go") and p not in deleted
    }
    return tuple(sorted(dirs & set(go_test_dirs)))


def _gap_reasons(inp: SelectionInput) -> list[str]:
    if inp.index_gap is None:
        return [
            "Cannot tell what changed since the index was built (its commit is not "
            "recorded, or not in this clone); run `repowise update` before selecting."
        ]
    if inp.gap is not None:
        return list(inp.gap.reasons)
    unseen = sorted(p for p in inp.index_gap if not is_documentation(p))
    if not unseen:
        return []
    return [
        f"The index predates {len(unseen)} changed file(s) outside this change "
        f"(e.g. {unseen[0]}), so its graph cannot see them; run `repowise update` "
        "before selecting."
    ]


# Past this many files changed since the index was built, tracing them would
# select nearly every test, so a full run is cheaper to decide. Ceiling: a file
# count, not a measure of how much of the suite they reach.
MAX_INDEX_GAP = 1000

# Read by tests or CI, never imported, so they cannot add a route to a change.
_GAP_INERT = frozenset({"CI configuration changed", "shared test data can change any test"})
_HELPER_REASON = "a shared test helper can change any test"
_GAP_TRACED = (None, "route", "package")


def _gap_kind(
    path: str, config: TestSelectionConfig, project_dirs: Collection[str] | None
) -> str | None:
    """``"route"``, ``"package"``, ``None`` (cannot reach a change), or a full-run reason."""
    if is_documentation(path):
        return None
    why = full_run_reason(path, config.full_run_on, project_dirs)
    if why == PACKAGE_INIT_REASON:
        return "package"
    if why is None or why == _HELPER_REASON or (why in _GAP_INERT and is_code_file(path)):
        return "route"
    return None if why in _GAP_INERT else why


@dataclass(frozen=True)
class GapPlan:
    """What the files changed between the indexed commit and the base mean for selection.

    *reasons* say why they force a full run, if they do. Otherwise
    *candidates* are the code files among them whose edges may have moved,
    *packages* the production ``__init__.py`` files among those, and, once
    :func:`with_rewired` has run, *rewired* the candidates whose edges did move
    and may now lead to the change, *unreached* those whose new edges lead
    nowhere near it (:func:`split_rewired`), and *targets* the files whose
    tests join the selection.
    """

    reasons: tuple[str, ...] = ()
    candidates: tuple[str, ...] = ()
    packages: frozenset[str] = frozenset()
    rewired: tuple[str, ...] = ()
    targets: tuple[str, ...] = ()
    unreached: tuple[str, ...] = ()


def plan_gap(
    index_gap: Collection[str],
    config: TestSelectionConfig,
    change: Collection[str] = (),
    project_dirs: Collection[str] | None = None,
) -> GapPlan:
    """Classify each file changed since the index was built, once.

    Nothing is traced when a file in *change* already forces a full run.

    A full run is forced when there are more than :data:`MAX_INDEX_GAP` of them
    (documentation aside), or when one is configuration that decides how every
    import resolves or what is built (a manifest, a lockfile, build or test
    config, ``tests.full_run_on``). Data and prose import nothing, so only code
    is a candidate.
    """
    from .import_drift import may_carry_edges

    counted = sorted(p for p in index_gap if not is_documentation(p))
    if len(counted) > MAX_INDEX_GAP:
        return GapPlan(
            reasons=(
                f"The index predates {len(counted)} changed file(s) outside this change "
                f"(e.g. {counted[0]}), more than the {MAX_INDEX_GAP} worth tracing; "
                "run `repowise update` before selecting.",
            )
        )
    kinds = {p: _gap_kind(p, config, project_dirs) for p in counted}
    triggers = [(p, k) for p, k in kinds.items() if k not in _GAP_TRACED]
    if triggers:
        path, why = triggers[0]
        return GapPlan(
            reasons=(
                f"{path} changed after the index was built ({len(triggers)} such): {why}; "
                "run `repowise update` before selecting.",
            )
        )
    if any(full_run_reason(p, config.full_run_on, project_dirs) for p in change):
        return GapPlan()
    candidates = tuple(p for p, k in kinds.items() if k is not None and may_carry_edges(p))
    return GapPlan(
        candidates=candidates,
        packages=frozenset(p for p in candidates if kinds[p] == "package"),
    )


def with_rewired(
    plan: GapPlan,
    rewired: Collection[str],
    indexed_files: Collection[str],
    unreached: Collection[str] = (),
) -> GapPlan:
    """*plan* with the candidates whose edges moved, and the files standing for them.

    A route the index cannot see from a test to the change must pass through a
    rewired file: up to the first such file on it, every file kept its edges,
    so the index has that part of the route. Selecting the tests that reach
    each rewired file therefore covers every new route. A production
    ``__init__.py`` runs for every module under its directory, an import the
    graph does not record, so it stands for all of them. Ceiling: an unchanged
    file whose import starts resolving to a file added since is not traced.
    *unreached* are rewired files left out (:func:`split_rewired`).
    """
    out = set(rewired)
    for path in set(rewired) & plan.packages:
        out.update(_files_under(path, indexed_files))
    return replace(
        plan,
        rewired=tuple(sorted(rewired)),
        targets=tuple(sorted(out)),
        unreached=tuple(sorted(unreached)),
    )


def split_rewired(
    plan: GapPlan,
    rewired: Collection[str],
    rewirings: Mapping[str, Rewiring | None],
    importers: Collection[Mapping[str, Collection[str]]],
    seeds: Collection[str],
    indexed_files: Collection[str],
    tests: Collection[str] = (),
    added: Collection[str] = (),
) -> tuple[list[str], list[str]]:
    """*rewired* split into the files a test may now reach *seeds* through, and the rest.

    *rewirings* (:func:`~.import_drift.rewiring`) say what each file's new
    version may reach that the index does not record; *importers* map a file
    to the files depending on it in the index (imports, package inits, calls);
    *seeds* are the files whose tests the selection runs; *tests* the index's
    test files, which the selection's walks never pass through, so neither
    does this one; *added* the files added since the index, which it has no
    edges for. One with a rewiring (read whole, every import and string
    gained) joins the walk like a rewired file; one without seeds it. A
    rewired file joins too when any of its imports or strings, gained or not,
    reaches an added file the walk holds.

    A route the index cannot see must leave the first rewired file on it by an
    edge the index lacks, and the rest of the route is again either in the
    index or leaves another rewired file the same way. So a rewired file
    stays when, in the index with every rewired file's new edges added, it
    reaches a seed: through edges the index has, a new import resolving to a
    file that does, or a gained string whose words name one. Stays too, and
    counts as reaching the change, a file whose rewiring is unknown, a
    production ``__init__.py`` (it stands for every module under it), a test
    file or test helper. The rest
    add no route to the change, so their tests are left out. Ceiling, as for a
    file whose imports did not move: a call or framework binding gained with
    no import or string is not seen.
    """
    reach: set[str] = set()
    stems: set[str] = set()
    dirs: set[str] = set()
    leaves = set(tests)
    new_files = set(added)
    # The words naming the added files the walk holds.
    added_stems: set[str] = set()
    added_dirs: set[str] = set()

    def grow(start: Iterable[str]) -> None:
        frontier = [f for f in dict.fromkeys(start) if f not in reach]
        while frontier:
            reach.update(frontier)
            _add_words(frontier, stems, dirs)
            _add_words([f for f in frontier if f in new_files], added_stems, added_dirs)
            fresh = [d for node in frontier for edges in importers for d in edges.get(node, ())]
            frontier = [d for d in dict.fromkeys(fresh) if d not in reach]
            # A test is reached, never passed through.
            reach.update(d for d in frontier if d in leaves)
            frontier = [d for d in frontier if d not in leaves]

    known = set(indexed_files) | new_files
    pending = {
        p: rw
        for p in dict.fromkeys([*rewired, *added])
        if p not in plan.packages
        # A test runs only itself, and may now walk a tree or spawn a process.
        and not is_test_related_path(p)
        and (rw := rewirings.get(p)) is not None
        and rw.imports <= known
    }
    # A kept file may lead to the change by edges unseen, so it seeds the walk;
    # a kept test runs only itself, so nothing reaches the change through it.
    unknown = [p for p in dict.fromkeys([*rewired, *added]) if p not in pending]
    grow([*seeds, *(p for p in unknown if p not in leaves)])
    while True:
        joined = [
            p
            for p, rw in pending.items()
            if p in reach
            or rw.imports & reach
            or _names(p, rw.names) & stems
            or rw.dirs & dirs
            or _names(p, rw.held) & added_stems
            or rw.held_dirs & added_dirs
        ]
        if not joined:
            break
        for p in joined:
            del pending[p]
        grow(joined)
    return sorted(p for p in rewired if p not in pending), sorted(p for p in rewired if p in pending)


# A module a name reaches through its directory: ``pkg`` names pkg/__init__.py.
_PACKAGE_FILES = frozenset({"__init__", "__main__", "index"})


def _add_words(paths: Iterable[str], stems: set[str], dirs: set[str]) -> None:
    """Add the words naming each file to *stems* (its name up to the first and
    the last dot; a code package file's directory instead, since every package
    shares the file's own name), and its directory names to *dirs*; a dotfile's
    words also without the dot, as a string's words are split."""
    for path in paths:
        p = PurePosixPath(path)
        name = p.name.lstrip(".")
        first = name.split(".", 1)[0]
        if first in _PACKAGE_FILES and p.parent.name and is_code_file(path):
            stems.add(p.parent.name)
        else:
            stems.update((first, p.stem, PurePosixPath(name).stem))
        dirs.update(part.lstrip(".") for part in p.parent.parts)


def _names(path: str, names: frozenset[str]) -> frozenset[str]:
    """*names* as they name files: a code package file's own name (``__init__``,
    ``index``) names a package through its directory, which a relative one
    (``./index``, ``../index``) leaves as one above the file's own. The word
    stays too, for the files it names directly (``index.html``, a root
    ``index.js``)."""
    if not names & _PACKAGE_FILES:
        return names
    return names | set(PurePosixPath(path).parent.parts)


def _files_under(init: str, files: Collection[str]) -> list[str]:
    parent = str(PurePosixPath(init).parent)
    return [f for f in files if parent == "." or f.startswith(f"{parent}/")]


def _gap_route_tests(
    targets: Collection[str], paths: list[str], ev: _Evidence
) -> tuple[list[_TestRef], list[str], dict[str, str]]:
    """The tests reaching each gap target, run-all reasons found on those routes, and why each runs."""
    tests: list[_TestRef] = []
    reasons: list[str] = []
    why: dict[str, str] = {}
    for path in sorted(set(targets) - set(paths)):
        found, _, route_reasons = _file_tests(path, ev, route_only=True)
        tests += found
        reasons += [f"Changed after the index was built: {r}" for r in route_reasons]
        for _, test_file in found:
            if test_file:
                why.setdefault(test_file, f"{path} changed after the index was built")
    return tests, reasons, why


_TestRef = tuple[str, str | None]  # (test id or file, the file it lives in)

# Bases that need no test of their own to be safe.
_SELF_SUFFICIENT = ("deleted-test", "test-package", "conftest")


@dataclass(frozen=True)
class _Evidence:
    """The tiers indexed by changed file, and what the checkout lacks."""

    covered: Mapping[str, list[_TestRef]]
    inferred: Mapping[str, list[tuple[str, str]]]
    unknown: frozenset[str]
    importers: Mapping[str, Collection[str]]
    missing: frozenset[str]
    deleted: frozenset[str]
    known_tests: tuple[str, ...]
    plugin_loader: str | None
    gap: frozenset[str] = frozenset()
    # Changed files their covering tests answer (``function_covered``), changed
    # files with module-level changes and the test files reading them
    # (``module_covered``), and the test files the per-test map measured
    # (``measured_test_files``).
    functions: frozenset[str] = frozenset()
    modules: Mapping[str, frozenset[str]] = field(default_factory=dict)
    measured: frozenset[str] = frozenset()
    # Tests every subset runs (unplaced and detected always-run).
    every_subset: frozenset[str] = frozenset()
    # Explanations that do not force a full run, gathered while deciding.
    notes: list[str] = field(default_factory=list)
    # Known tests under each directory set (:func:`_known_under`), per selection.
    under_memo: dict[frozenset[str], list[str]] = field(default_factory=dict, compare=False)
    # Test files evidence or a changed scope file reached, and ``{test file:
    # (changed file, scope on its route)}`` for those a route's scope expanded to.
    reached: set[str] = field(default_factory=set, compare=False)
    # ``{test helper no test imports: the test code naming it}`` (``helper_readers``);
    # a helper absent was not read for, so its users stay unknown.
    readers: Mapping[str, Collection[str]] = field(default_factory=dict)
    broadcast: dict[str, tuple[str, str]] = field(default_factory=dict, compare=False)

    @classmethod
    def of(cls, inp: SelectionInput, deleted: set[str]) -> _Evidence:
        covered: dict[str, list[_TestRef]] = {}
        for test_id, info in (inp.tiers.get("covered") or {}).items():
            for source in info.get("source_files", ()):
                covered.setdefault(source, []).append((test_id, info.get("test_file") or None))
        inferred: dict[str, list[tuple[str, str]]] = {}
        for row in inp.tiers.get("inferred") or ():
            inferred.setdefault(row["source_file"], []).append((row["test_file"], row["via"]))
        return cls(
            covered=covered,
            inferred=inferred,
            unknown=frozenset(inp.tiers.get("unknown") or ()),
            importers=inp.tiers.get("helper_importers") or {},
            missing=frozenset(inp.missing),
            deleted=frozenset(deleted),
            known_tests=tuple(inp.known_tests),
            plugin_loader=inp.plugin_loader,
            gap=frozenset(inp.index_gap or ()),
            functions=frozenset(inp.tiers.get("function_covered") or ()),
            modules={p: frozenset(t) for p, t in (inp.tiers.get("module_covered") or {}).items()},
            measured=frozenset(inp.tiers.get("measured_test_files") or ()),
            readers=inp.tiers.get("helper_readers") or {},
            every_subset=frozenset(inp.unplaced_tests) | frozenset(inp.always_run_tests),
        )

    def found(self, path: str) -> list[_TestRef]:
        """What the graph named for *path*, a name-shaped guess excluded."""
        return [(t, t) for t, via in self.inferred.get(path, ()) if via != "filename-pattern"]

    def guesses(self, path: str) -> list[str]:
        return [t for t, via in self.inferred.get(path, ()) if via == "filename-pattern"]

    @functools.cached_property
    def known(self) -> frozenset[str]:
        return frozenset(self.known_tests)

    def named(self, path: str) -> bool:
        """Whether *path* is a test by its name (a ``.test`` file by being known)."""
        return is_runnable_test(path, is_test=True if path in self.known else None)

    @functools.cached_property
    def shows_by_name(self) -> bool:
        """Whether some known test is one by its name."""
        return any(map(self.named, self.known))

    def vouched(self, tests: Iterable[_TestRef]) -> bool:
        """Whether *tests* hold one its name shows. Texts are read on a best effort,
        so tests only their text shows may not be all there are."""
        return any(f is None or self.named(f) for _, f in tests)

    def present(self, tests: list[_TestRef]) -> list[_TestRef]:
        """*tests* the checkout still has; a test this change deletes is gone."""
        return [(t, f) for t, f in tests if f not in self.missing and f not in self.deleted]


def _tests_per_file(
    code: list[str], ev: _Evidence
) -> tuple[dict[str, tuple[list[_TestRef], str]], list[str]]:
    """``{path: ([(test id or file, test file)], basis)}`` and the run-all reasons."""
    reasons = _stale_index_reasons(ev)
    out: dict[str, tuple[list[_TestRef], str]] = {}
    for path in code:
        tests, basis, file_reasons = _file_tests(path, ev)
        out[path] = (tests, basis)
        reasons += file_reasons
    return out, reasons


def _stale_index_reasons(ev: _Evidence) -> list[str]:
    # A missing test that changed since the index was built was deleted then.
    stale = sorted(ev.missing - ev.deleted - ev.gap)
    if not stale:
        return []
    return [
        f"{stale[0]} is a test the index names but the checkout does not have "
        f"({len(stale)} such), so the index is out of date; run `repowise update`."
    ]


def _file_tests(
    path: str, ev: _Evidence, *, route_only: bool = False
) -> tuple[list[_TestRef], str, list[str]]:
    """One changed file's tests, the evidence behind them, and any run-all reasons.

    With *route_only* the file only links tests to the change (it changed before
    the base), so having no test of its own is not a reason.
    """
    found = ev.found(path)
    covered = _covering(path, ev)
    readers = [(t, t) for t in sorted(ev.modules.get(path, ()))]
    tests = ev.present([*covered, *found, *readers])
    basis = _basis(path, ev.covered, ev.inferred, ev.unknown)
    scopes, basis = _scope_files(path, found, basis)
    tests = _function_scoped(path, _expand_scopes(path, tests, scopes, ev), covered, ev)
    # A test only its text shows (``test/base.js``) runs, and is also treated as
    # the helper its name says: other tests may use it without an import.
    own_helper = is_test_helper(path) and not ev.named(path)
    helpers = sorted(
        {f for _, f in found if f is not None and not ev.named(f)}
        - ev.deleted
        - scopes
        - {path}
    )
    read_by = _read_by_tests([path] if own_helper else helpers, ev)
    tests += ev.present([(t, t) for found in read_by.values() for t in found])
    drop = ({*helpers, path} if own_helper else set(helpers)) - ev.known
    tests = [(t, f) for t, f in tests if f is None or f not in drop]
    if own_helper:
        return tests, "helper-importers", _own_helper_reasons(path, ev, read_by)

    reasons = _helper_route_reasons(path, helpers, tests, ev, read_by)
    reasons += _unfiled_reasons(path, tests)
    # A deleted test needs no run of its own; the tests importing it do.
    if path in ev.deleted and is_runnable_test(path):
        basis = "deleted-test"
    shown = ev.present(covered) or ev.vouched(tests)
    if not (route_only or shown or helpers or basis in _SELF_SUFFICIENT):
        reasons.append(_no_test_reason(path, basis, ev))
    return tests, basis, reasons


def _covering(path: str, ev: _Evidence) -> list[_TestRef]:
    """*path*'s covering tests; whole files for a file answered by its changed functions,
    since a fixture set up once per file runs the change for every test sharing it
    while coverage credits only the first."""
    covered = ev.covered.get(path, ())
    if path in ev.functions:
        return [(f, f) if f else (t, f) for t, f in covered]
    return list(covered)


def _function_scoped(
    path: str, tests: list[_TestRef], covered: list[_TestRef], ev: _Evidence
) -> list[_TestRef]:
    """*tests* less the measured tests the per-test map says cannot see the change.

    For a file answered by its changed functions, those not covering them: they
    only import them. For a module-level change, those that ran no code reading
    a changed name and import none. One the map never ran stays, and so does a
    changed test itself, whose new cases the map has not seen."""
    if path in ev.functions:
        mine = {f for _, f in covered}
    elif path in ev.modules:
        mine = set(ev.modules[path])
    else:
        return tests
    return [(t, f) for t, f in tests if f in mine or f == path or f not in ev.measured]


def _scope_files(path: str, found: list[_TestRef], basis: str) -> tuple[set[str], str]:
    """Test-package ``__init__.py`` / ``conftest.py`` files on *path*'s routes, or itself.

    Each runs for every test under its directory, so it stands for those tests
    rather than for itself.
    """
    scopes = {f for _, f in found if f and scope_kind(f)}
    if kind := scope_kind(path):
        scopes.add(path)
        basis = kind
    return scopes, basis


def _expand_scopes(
    path: str, tests: list[_TestRef], scopes: set[str], ev: _Evidence
) -> list[_TestRef]:
    """*tests* with each scope file replaced by the tests under its directory.

    Records what reached *path* (:attr:`_Evidence.reached`), and each test only
    a scope on its route, not *path* itself, put in (:attr:`_Evidence.broadcast`).
    """
    kept = [(t, f) for t, f in tests if f not in scopes]
    dirs = {str(PurePosixPath(i).parent) for i in scopes}
    under = [t for t in _known_under(ev, dirs) if t not in ev.deleted]
    own = set(_known_under(ev, {str(PurePosixPath(path).parent)})) if path in scopes else set()
    spread = {t for t, via in ev.inferred.get(path, ()) if via == BROADCAST_VIA}
    ev.reached.update({f for _, f in kept if f and f not in spread} | own)
    route_scopes = sorted(scopes - {path}, key=lambda s: -len(s))
    for t in spread:
        ev.broadcast.setdefault(t, (path, _scope_over(t, route_scopes)))
    for scope in route_scopes:
        for t in _known_under(ev, {str(PurePosixPath(scope).parent)}):
            ev.broadcast.setdefault(t, (path, scope))
    return kept + [(t, t) for t in under]


def _scope_over(test: str, scopes: list[str]) -> str:
    """The first of *scopes* whose directory holds *test*, else the first (a test
    reached through an importer elsewhere), else ``""``."""
    return next(
        (s for s in scopes if _under({str(PurePosixPath(s).parent)}, [test])),
        scopes[0] if scopes else "",
    )


def _known_under(ev: _Evidence, dirs: Collection[str]) -> list[str]:
    """Known tests below any of *dirs*, worked out once per directory set per selection."""
    key = frozenset(dirs)
    if key not in ev.under_memo:
        ev.under_memo[key] = _under(key, ev.known_tests)
    return ev.under_memo[key]


def _read_by_tests(helpers: list[str], ev: _Evidence) -> dict[str, list[str]]:
    """``{helper no test imports: the tests naming it}`` for each only runnable tests name.

    Those tests are all its users (:func:`~.fixture_readers.helper_readers`), and
    none may be one (a type-check input, a script run by hand). A helper other
    test code names (a conftest, another helper), or that was not read for,
    keeps its users unknown.
    """
    out: dict[str, list[str]] = {}
    for h in helpers:
        if ev.importers.get(h) or h not in ev.readers:
            continue
        found = list(ev.readers[h])
        if all(is_runnable_test(r) for r in found):
            out[h] = found
    return out


def _read_by_notes(read_by: Mapping[str, list[str]], ev: _Evidence) -> None:
    """Say once per helper why it forces no full run."""
    for h, found in read_by.items():
        note = (
            f"{h} is a test helper no test imports; the {len(found)} test file(s) naming it "
            f"run for it (e.g. {found[0]})."
            if found
            else f"{h} is a test helper no test imports or names, so no test runs it."
        )
        if note not in ev.notes:
            ev.notes.append(note)


def _own_helper_reasons(
    path: str, ev: _Evidence, read_by: Mapping[str, list[str]] | None = None
) -> list[str]:
    """A changed helper stands for its importers, or the tests naming it; else it is unknown."""
    if plugin := _plugin_reason(path, ev):
        return [plugin]
    if ev.importers.get(path):
        return []
    if read_by and path in read_by:
        _read_by_notes(read_by, ev)
        return []
    return [
        f"{path} is a test helper no test imports; tests that use it without an "
        "import are not tracked."
    ]


def _plugin_reason(helper: str, ev: _Evidence) -> str | None:
    """A Python helper may be a plugin, whose fixtures reach tests that never import it."""
    if not (ev.plugin_loader and helper.endswith(PYTHON_SUFFIXES)):
        return None
    return (
        f"{helper} is a test helper and {ev.plugin_loader} loads pytest plugins by "
        "name, so tests that use its fixtures without an import are not tracked."
    )


def _helper_route_reasons(
    path: str,
    helpers: list[str],
    tests: list[_TestRef],
    ev: _Evidence,
    read_by: Mapping[str, list[str]],
) -> list[str]:
    """A helper on a route stands for its importers, which the walk adds beside it.

    One no test imports is used some other way (a fixture, a plugin), so its
    users are unknown, unless only runnable tests name it (*read_by*, which
    the caller adds), or every known test already runs for *path*: then no
    user it could have is left out. Any language counts, since a test can
    start a helper in another language by path.
    """
    plugins = [r for h in helpers if (r := _plugin_reason(h, ev))]
    if plugins:
        return [f"{path} is reached through a test helper: {plugins[0]}"]
    _read_by_notes(read_by, ev)
    unimported = [h for h in helpers if not ev.importers.get(h) and h not in read_by]
    if unimported and _all_tests_selected(tests, ev):
        ev.notes.extend(
            f"{path} is reached through the test helper {h}, which no test imports, "
            "but every known test already runs for that change."
            for h in unimported
        )
        return []
    if not unimported:
        return []
    return [
        f"{path} is reached through the test helper {unimported[0]}, and no test "
        "imports that helper; tests that use it without an import are not tracked."
    ]


def _all_tests_selected(tests: list[_TestRef], ev: _Evidence) -> bool:
    """Whether *tests*, with the tests every selection runs, hold every known test."""
    selected = {f for _, f in tests if f} | ev.every_subset
    return ev.shows_by_name and ev.known <= selected


def _unfiled_reasons(path: str, tests: list[_TestRef]) -> list[str]:
    return [
        f"Coverage names {test_id} for {path}, but not its file."
        for test_id, test_file in tests
        if test_file is None
    ]


def _no_test_reason(path: str, basis: str, ev: _Evidence) -> str:
    """Why a changed file with no test left forces a full run."""
    if path in ev.deleted:
        return f"{path} was deleted and no test is known to have used it."
    if guesses := ev.guesses(path):
        return f"{path}: only a filename guess names a test ({guesses[0]})."
    if basis in ("unknown", "none"):
        return f"{path}: no coverage, no test reaching it in the graph, no paired test."
    return f"{path}: its only known tests are not in the checkout."


def _tests_under(inits: Collection[str], known_tests: Collection[str]) -> list[str]:
    """Every known test below the directory of each scope file."""
    return _under({str(PurePosixPath(i).parent) for i in inits}, known_tests)


def _under(dirs: Collection[str], files: Collection[str]) -> list[str]:
    return [f for f in files if any(d == "." or f.startswith(f"{d}/") for d in dirs)]


def runnable_tests(test_files: Iterable[str]) -> list[str]:
    """The files of *test_files* a runner collects tests from, by path."""
    return sorted(t for t in test_files if is_runnable_test(t, is_test=True))


def expand_test_scopes(
    tests: Iterable[str], test_files: Collection[str], runnable: Collection[str] | None = None
) -> list[str]:
    """*tests* as a run list: each scope file replaced by the tests under its directory.

    A graph walk reports a ``conftest.py`` or test-package ``__init__.py`` it
    stopped at, but pytest collects nothing from either; the tests they run for
    are the runnable ones among *test_files* below their directory, the same
    expansion the selection makes. Order is kept and duplicates dropped; a scope
    with no runnable test under it drops out. *runnable* is :func:`runnable_tests`
    of *test_files*, for a caller expanding many lists.
    """
    tests = list(tests)
    if not any(scope_kind(t) for t in tests):
        return list(dict.fromkeys(tests))
    if runnable is None:
        runnable = runnable_tests(test_files)
    out: dict[str, None] = {}
    for test in tests:
        for expanded in _tests_under([test], runnable) if scope_kind(test) else (test,):
            out.setdefault(expanded)
    return list(out)


_VIAS = (
    "changed-test",
    "call-graph",
    "import-graph",
    PACKAGE_INIT_VIA,
    "conftest-fixture",
    "conftest-import-check",
    BROADCAST_VIA,
    "filename-pattern",
)


def _basis(
    path: str,
    covered: Mapping[str, Any],
    inferred: Mapping[str, list[tuple[str, str]]],
    unknown: set[str],
) -> str:
    """The strongest evidence behind *path*'s tests."""
    if path in covered:
        return "coverage"
    vias = {via for _, via in inferred.get(path, ())}
    for via in _VIAS:
        if via in vias:
            return via
    return "unknown" if path in unknown else "none"


def _runnable(selected: list[_TestRef]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """``(tests, test_files)``: node ids and whole files, deduplicated, stable.

    A node id whose whole file is selected anyway is dropped.
    """
    files: dict[str, None] = {}
    whole: set[str] = set()
    ids: dict[str, None] = {}
    for test, test_file in selected:
        if test_file is None:
            continue
        files[test_file] = None
        node = _node_id(test, test_file)
        if node == test_file:
            whole.add(test_file)
        ids[node] = None
    tests = [t for t in ids if t in whole or t.split("::", 1)[0] not in whole]
    return tuple(tests), tuple(files)


def _node_id(test_id: str, test_file: str) -> str:
    """A runnable id: ``file::name`` rebased on the resolved file, else the file."""
    test_id = nodeid_without_phase(test_id)
    if "::" not in test_id:
        return test_file
    return f"{test_file}::{test_id.split('::', 1)[1]}"
