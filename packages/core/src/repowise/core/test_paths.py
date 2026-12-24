"""Single home for "is this path test material?".

Fourteen implementations of this question used to live across ingestion,
analysis, generation and the server, and they disagreed on real layouts
(#1103). This module is the one answer. It sits beside :mod:`exclusion` for the
same reason that one does: the question is asked both during ingestion and at
query time, so it cannot live under ``ingestion/`` without the server importing
across a layer to reach it.

**The decision is made once, at ingestion.** :func:`is_test_related_path` is
what stamps ``FileInfo.is_test`` (``ingestion/traverser.py``), which is carried
onto graph nodes and persisted as ``GraphNode.is_test``. Any caller holding a
``FileInfo`` or a graph node should read that flag rather than call back in
here. The functions below are for callers that genuinely only have a path
string, chiefly the MCP tools ranking wiki-page rows: they exist so that the
fallback and the stored flag can never disagree, because they are the same code.

**Test versus test support.** ``conftest.py`` is not a test — pytest collects no
tests from it, it is a per-directory fixture plugin. But a refactoring detector
that skips tests wants to skip it too, while search should still surface it when
someone asks where the fixtures are. So the two are separate questions:
:func:`is_test_path` for tests, :func:`is_test_support_path` for the
infrastructure around them, and :func:`is_test_related_path` for the callers
that mean "either". Pick deliberately at the call site; do not reach for
``is_test_related_path`` by default.

**Conventions are data, not code.** Every pattern comes from the language
registry, where each language already declares its own conventions on its spec.
Adding an ecosystem is a row on a spec, not an edit here. That is also why
``.test.mts``/``.spec.cts`` need no mention anywhere: ``.test.`` and ``.spec.``
are registry *infixes*, so every extension that will ever exist is covered by
construction. The suffix-list copies that had to be edited per extension are
what let #288 regress twice.

**Matching is anchored.** Directory rules compare whole words of a path
segment and filename rules compare stems, never substrings. An unanchored
``test[s_/]`` substring is what made ``src/latest/api.py`` and
``protest/main.py`` read as tests to community assignment. A segment's words are
what ``-``, ``_`` and ``.`` separate, so ``e2e-tests/`` and ``integration_test/``
are test trees while ``latest/`` and ``contest/`` stay single words that are not.

**Filename rules are source rules.** ``test_``, ``_test`` and ``.test.`` name a
test only on a source-language file: ``tsconfig.test.json`` and
``workflows/release.test.yml`` are configuration that happens to share the word.

**A Python test name needs pytest to agree.** ``test_x.py`` outside any test
directory is a test only if pytest would collect it: when the nearest pytest
config sets ``testpaths`` or ``python_files`` that leave it out, it is a
production module named for what it does (``core/test_selection.py``). Pass
*roots* (:mod:`.pytest_roots`) for that; without it the name decides, which is
what pytest does with no config. Other languages keep their name rules: a Go
``_test.go`` or a ``.test.ts`` is a test by its toolchain's own convention.
Ingestion passes *roots* when it stamps ``is_test``; path-only callers that
pass none answer by name, so read the stored flag where one is at hand.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import cache, lru_cache
from pathlib import PurePath, PurePosixPath
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Collection

    from .dotnet_test_projects import DotnetTestProjects
    from .js_test_roots import JsTestRoots
    from .phpunit_roots import PhpunitRoots
    from .pytest_roots import PytestRoots

    # Whether a repo-relative directory holds a package manifest.
    PackageRootProbe = Callable[[str], bool]

# Directory segments that mark every file beneath them as test material,
# whatever the filename. ``__test__`` is the Jest variant of ``__tests__``;
# ``integration_test`` is the directory Flutter's integration tests must live in;
# ``testsuite`` is the one-word suite directory (``gcc/testsuite/``, ``flask/testsuite/``);
# ``itests`` is the one-word integration suite directory (jbang's scripts its
# integration tests run, Apache Karaf's and Camel's ``itests/``);
# ``test-d`` is where tsd reads a package's type tests from by default.
# Ceiling: a product package named ``testsuite`` (a library for running suites)
# reads as test material too; none seen so far.
_TEST_DIR_TOKENS: frozenset[str] = frozenset(
    {
        "test",
        "tests",
        "__tests__",
        "__test__",
        "e2e",
        "integration_test",
        "testsuite",
        "itests",
        "test-d",
    }
)

# A compound segment (``e2e-tests``, ``pkg_tests``, ``client-e2e``) is a test
# tree when its last word, the head of the compound, is one of these. Only the
# head counts: ``test-api/`` (reference docs), ``test-tools/`` and
# ``e2e-project/`` (a generator) are *about* testing. Singular ``test`` is not a
# head word in any spelling, because a compound ending in it names a single
# thing - ``unit-test/`` an executor, ``component-test/`` a generator,
# ``assets_smoke_test/`` an example project, ``svg_test/`` a helper package -
# far more often than it names a suite.
_TEST_DIR_HEAD_WORDS: frozenset[str] = frozenset({"tests", "e2e"})

# Two-word heads that name a suite of tests: a Gradle module of shared test
# classes (``ktor-server-test-suites/jvm/src/``) or serde's ``test_suite/no_std/src/``.
# Only as a build module, so a ``src`` root must sit below it: a product feature
# folder (``src/features/test-suite/``) or a docs page set (``docs/test-suites/``)
# stays as it is. ``suite`` alone is not one (``office-suite/``).
_TEST_DIR_HEAD_PAIRS: frozenset[tuple[str, str]] = frozenset(
    {("test", "suite"), ("test", "suites")}
)

# The same head written in PascalCase or camelCase, one word with no separator:
# ``UnitTests/``, ``UITests/``, ``FuzzTests/``, ``AdvancedPaste.UnitTests/``.
# Plural only, for the reason above (``HitTest/`` is a UI feature), and matched
# on the original case so ``contests/`` stays one lowercase word. Ceiling: a
# product folder that names a kind of test it runs for users (``LoadTests/``,
# ``ABTests/``, ``PenTests/``) reads as a test tree too; none seen so far.
_CAMEL_TESTS_HEAD_RE = re.compile(r"[A-Za-z0-9]Tests$")

# Gradle builds keep integration suites and the apps or plugins they load in
# their own projects, in a folder named for the suite:
# ``qa/<project>/src/<source set>/<java|resources|...>``, and spring-boot's
# ``smoke-test/<app>/src/main/java`` sample apps that exist only for that suite.
# The full JVM source-set shape is required, so a ``qa/`` package of tooling
# (``packages/qa/cli/src/main.ts``) or a ``smoke-test/src/cli.ts`` stays
# production. Exact names only: ``assets_smoke_test/`` is an example project.
_TEST_PROJECT_CONTAINERS: frozenset[str] = frozenset({"qa", "smoke-test", "integration-test"})
_JVM_CODE_ROOTS: frozenset[str] = frozenset({"java", "kotlin", "groovy", "scala"})
_JVM_SOURCE_ROOTS: frozenset[str] = _JVM_CODE_ROOTS | {"resources"}

# GitHub's repository-metadata directory; see ``_classify``.
_REPO_METADATA_DIR = ".github"

# Inside a JavaScript-family ``src`` tree a ``tests/`` folder is as often a
# product feature (a Tests page, the components behind it) as a suite, and
# Jest, Vitest and Playwright collect there by file name, never by folder. So
# below ``src`` it makes no test tree for these files: a ``.test.``/``.spec.``
# name, ``__tests__/`` and the scaffolding directories still do. A ``tests/``
# outside ``src`` keeps counting, because Mocha, AVA and ``node --test`` collect
# a whole ``test(s)/`` folder by default. Ceiling: an AVA or Mocha run pointed at
# a ``src/**/tests/`` folder of plainly named files reads as production; reading
# the runner config's globs would settle that case.
_SOURCE_TREE = "src"
_FEATURE_NAMED_TESTS_DIR = "tests"

# A file-system router turns each folder under its root into a URL segment, so
# a ``test/`` folder there is the page or endpoint served at ``/test``
# (``app/api/email/[id]/test/route.ts``), not a suite. Below a root, a
# ``test``/``tests`` folder makes no test tree for a file the router serves; a
# ``.test.``/``.spec.`` name and ``__tests__/`` still do, and a ``test/`` above
# the root (a fixture app inside a suite) still counts. Each row is a root and
# what a served file looks like beneath it:
#   Next.js App Router ``app/``: the convention basenames (route, page, ...)
#   Remix ``app/routes/``: any script file
#   SvelteKit ``src/routes/``: the ``+`` files (``+page.svelte``, ``+server.ts``)
#   Next.js, Nuxt and Astro ``pages/``: any script, component or Markdown page
#   Nuxt/Nitro ``server/api/`` and ``server/routes/``: any script file
# Which framework a repo runs is read from package.json in
# ``ingestion/framework_facts/``; this classifier is path-only and memoized,
# so it keys on the root plus a served-file shape instead. Ceiling: a repo with
# no router that keeps plainly named suites or helpers under ``pages/test/``,
# ``server/routes/tests/`` (an Express backend) or ``app/test/route.ts`` reads
# as production; passing framework facts in as context would settle that case.
_ROUTER_URL_TEST_SEGMENTS: frozenset[str] = frozenset({"test", "tests"})
_NEXT_APP_ROUTE_STEMS: frozenset[str] = frozenset(
    {
        "page", "layout", "route", "template", "default", "error", "loading",
        "not-found", "global-error", "forbidden", "unauthorized",
    }
)  # fmt: skip
_PAGE_EXTS: frozenset[str] = frozenset({".vue", ".svelte", ".astro", ".md", ".mdx"})

# A JVM build module of shared test helpers (``orders-test-utilities/src/main/java``):
# its main source set is what other modules' tests compile against. Only with the
# JVM source-set shape: npm packages of the same name are published entry points.
_JVM_SUPPORT_MODULE_WORDS: frozenset[str] = frozenset(
    {"utilities", "utils", "util", "support", "fixtures", "helpers", "harness"}
)

# The separators a directory segment splits into words on.
_SEGMENT_WORD_SEPARATORS = re.compile(r"[-_.]+")

# Tokens that also name non-test directories in the wild: "spec(s)" is as often
# OpenAPI/language specifications as it is RSpec, and "t" is a single letter
# that shows up in real directory names. These count only when the
# filename corroborates, or when the file's own language declares the token
# (Ruby's spec/ needs no corroboration - a Ruby file under spec/ is RSpec
# material whatever its name; Python's and Perl's t/ likewise - a Python or
# Perl file under t/ is test material whatever its name). A language declares
# its tokens with ``test_dir_tokens`` on its spec.
_AMBIGUOUS_TEST_DIR_TOKENS: frozenset[str] = frozenset({"spec", "specs", "t"})

# A whole module named for testing and nothing else: Django's per-app
# ``myapp/tests.py`` and Rust's ``#[cfg(test)] mod tests;`` in ``tests.rs``,
# which no prefix/suffix/infix rule catches. Those two languages only: elsewhere
# a bare ``test.ts`` or ``test.sh`` is as often an example or a script that
# exercises something by hand as it is a suite. Matched against
# the filename's own case, deliberately: a lowercase ``tests.py`` is the
# snake_case-module convention, while a capitalised ``Test.java`` is a class
# named Test and may be production code - which is why the registry's camel rule
# requires a lowercase boundary and excludes it. Ceiling: if a third language
# ever needs it, this moves onto the language specs like everything else here.
_TEST_EXACT_STEMS: frozenset[str] = frozenset({"test", "tests"})

# Directories that hold the scaffolding rather than the tests. These only count
# inside a test tree: ``src/helpers/`` is production code, ``tests/helpers/`` is
# not. A test-shaped filename still wins over them, so
# ``tests/helpers/test_builders.py`` stays a test.
_SUPPORT_DIR_TOKENS: frozenset[str] = frozenset(
    {"fixtures", "factories", "support", "helpers", "mocks"}
)

# Filename stems that mark scaffolding/fixtures when sitting inside a test
# tree (e.g. ``e2e/fixtures.ts``, ``tests/setup_tests.py``). They do not mark
# files outside a test tree because bare "fixtures" or "fixture" is an ordinary
# word in production domains (e.g. ``src/fixtures.py``).
_SUPPORT_STEMS_IN_TEST_TREE: frozenset[str] = frozenset(
    {"fixture", "fixtures", "setup-tests", "setup_tests", "setuptests"}
)

# Scaffolding directories whose names mean test material *wherever* they sit,
# because nothing else is ever called this. Bare ``fixtures`` deliberately stays
# out of this set and above: it is an ordinary English word that names real
# product directories (a sports app's fixtures list), and on this repo plus its
# two siblings 230 of 231 ``fixtures/`` files already sit inside a test tree, so
# the tree requirement costs nothing and the widening would buy nothing.
# ``__fixtures__`` and ``__mocks__`` are the same convention with the JS dunder
# wrapper that ``__tests__`` uses, and carry no other meaning. Jest reads manual
# mocks from a root ``__mocks__/`` beside ``node_modules`` and from a
# ``__mocks__/`` beside the module it replaces, so neither sits in a test tree
# (#2662); bare ``mocks`` stays above, because it names product code too.
# ``testdata`` is the Go convention the toolchain itself reserves - ``go build``
# ignores any directory of that name - which is why it needs no Go file to
# corroborate it: the golden files inside are JSON and YAML, and asking the
# file's own language would never fire on them. ``__snapshots__`` is where Jest
# and Vitest write the ``.snap`` output a snapshot test compares against; the
# ``.test.`` infix used to catch those files by accident, and stopped once
# filename rules became source rules.
# jscodeshift keeps codemod input and expected output in ``__testfixtures__``
# beside the transform, so those files are test support wherever they sit too.
# ``.semgrep/`` is the directory Semgrep reads a repository's own rules from
# when no config is named. The rules are YAML; a source file beside one is the
# target ``semgrep --test`` checks it against (``# ruleid:`` comments mark the
# lines it must match), written to hold the very pattern the rule forbids.
#
# Support rather than test, deliberately: golden data is what a test reads, not
# a test. So the union counts it (#1103's reporter asked for exactly that) while
# search, which uses ``is_test_path``, still surfaces the golden file by name.
# Matched on the segment's words run together too, so ``test-data/`` and
# ``test_data/`` are the same golden data rather than a test tree.
_SUPPORT_DIR_TOKENS_ANYWHERE: frozenset[str] = frozenset(
    {
        "__fixtures__",
        "__mocks__",
        "__snapshots__",
        "__testfixtures__",
        "testdata",
        ".semgrep",
        ".storybook",
    }
)

# Helper directories named for tests, matched on the segment's words run
# together like ``testdata`` above: ``test-helpers/``, ``test_utils/``,
# ``testutil/`` (Go), ``test-support/``. They hold the mocks, render rigs and
# fixtures only tests import, so they count wherever they sit, where the bare
# ``helpers``/``support`` words above need a test tree around them.
#
# Unlike golden data, a helper directory can ship: preact's ``test-utils/`` is a
# package of its own published as ``preact/test-utils``. So one that is a
# package root (holds a registry package manifest) stays production. Path-only
# callers can see that only when the manifest is the path itself
# (``test-utils/package.json``); ingestion passes ``package_root`` so every file
# beneath one reads as production too. Known miss: react-dom's
# ``src/test-utils/`` is re-exported as the public ``react-dom/test-utils`` from
# a manifest one level up, and reads as support. ``testing`` stays out: it names
# shipped packages (Laravel's ``Illuminate/Testing``, Go helper libraries).
_SUPPORT_DIR_WORDS_UNLESS_PACKAGE: frozenset[str] = frozenset(
    {"testhelpers", "testhelper", "testutils", "testutil", "testsupport"}
)


# A source file whose name ends in "test" and a scaffolding word is the support
# for some module's tests: ``bot.test-harness.ts``, ``card-test-helpers.ts``,
# ``test-support.mjs``. Words split as directory segments do. Not ``spec``,
# which ``spec_utils.py`` uses for OpenAPI tooling, and not ``utils``: React
# and Preact publish ``test-utils.js`` as a package entry.
_SUPPORT_NAME_WORDS: frozenset[str] = frozenset(
    {"harness", "support", "helper", "helpers", "mock", "mocks", "fixture", "fixtures", "setup"}
)

# ``utils`` reads as support only when a dot ties it to a module
# (``foo.test-utils.ts``), which no published ``test-utils`` entry is named.
_QUALIFIED_SUPPORT_NAME_WORDS: frozenset[str] = frozenset({"utils", "util"})


@dataclass(frozen=True, slots=True)
class _Conventions:
    """The registry-declared halves of the rules, resolved once."""

    stem_prefixes: tuple[str, ...]
    stem_suffixes: tuple[str, ...]
    infixes: tuple[str, ...]
    test_exts: frozenset[str]
    source_exts: frozenset[str]
    exact_stem_exts: frozenset[str]
    camel_res: dict[str, re.Pattern[str]]
    camel_prefix_res: dict[str, re.Pattern[str]]
    support_stems: frozenset[str]
    support_camel_res: dict[str, re.Pattern[str]]
    dir_paths: tuple[tuple[str, ...], ...]
    dir_wildcards: tuple[tuple[str, str], ...]
    dir_suffixes: tuple[str, ...]
    unambiguous_dir_suffixes: tuple[str, ...]
    lang_dir_tokens: dict[str, frozenset[str]]
    #: The same tokens keyed by file extension, for a caller with no language.
    ext_dir_tokens: dict[str, frozenset[str]]
    manifest_names: frozenset[str]
    js_family_exts: frozenset[str]


@cache
def _conventions() -> _Conventions:
    """Resolve the language registry on first use, not at import.

    The registry lives under ``ingestion/``, and importing anything from there
    runs ``ingestion/__init__``, which imports the traverser, which imports this
    module. Deferring the import breaks that cycle and costs one branch per
    call. ``spec_`` is carried over from the rule the traverser used to hold:
    the registry declares the ``_spec`` suffix and the ``spec_helper`` stem but
    no prefix, and dropping it would unclassify RSpec-style ``spec_foo.rb``.
    """
    from .ingestion.languages.registry import REGISTRY
    from .ingestion.models import TS_JS_LANGUAGES

    return _Conventions(
        stem_prefixes=tuple(sorted({*REGISTRY.test_stem_prefixes(), "spec_"})),
        stem_suffixes=REGISTRY.test_stem_suffixes(),
        infixes=REGISTRY.test_infixes(),
        test_exts=REGISTRY.test_extensions(),
        source_exts=REGISTRY.all_code_extensions(),
        exact_stem_exts=REGISTRY.extensions_for(("python", "rust")),
        camel_res=REGISTRY.camel_test_res_by_extension(),
        camel_prefix_res=REGISTRY.camel_test_prefix_res_by_extension(),
        support_stems=REGISTRY.test_fixture_stems(),
        support_camel_res=REGISTRY.camel_fixture_res_by_extension(),
        # Multi-segment test roots (src/test/java, src/it/scala) and the
        # ``*``-segment Gradle source-set form (src/*Test matches src/jvmTest).
        dir_paths=tuple(tuple(p.split("/")) for p in REGISTRY.test_dir_paths() if "*" not in p),
        dir_wildcards=tuple(
            (p.split("/")[0], p.split("/")[1].lstrip("*"))
            for p in REGISTRY.test_dir_paths()
            if "*" in p
        ),
        # Case-sensitive .NET sibling project dirs (Foo.Tests/, Foo.Specs/).
        dir_suffixes=REGISTRY.test_dir_suffixes(),
        # Without the ``spec`` forms, which also name specification projects.
        unambiguous_dir_suffixes=tuple(
            s
            for s in REGISTRY.test_dir_suffixes()
            if s.lstrip(".").lower() not in _AMBIGUOUS_TEST_DIR_TOKENS
        ),
        lang_dir_tokens=REGISTRY.test_dir_tokens_by_language(),
        ext_dir_tokens={
            ext: tokens
            for lang, tokens in REGISTRY.test_dir_tokens_by_language().items()
            for ext in REGISTRY.extensions_for((lang,))
        },
        manifest_names=REGISTRY.package_manifest_filenames(),
        js_family_exts=REGISTRY.extensions_for(TS_JS_LANGUAGES),
    )


def _parts(path: str) -> tuple[list[str], list[str]]:
    """Original-case and lowercased path segments, filename last.

    Original case is preserved because two rules are deliberately
    case-sensitive: camel-boundary filenames (``FooTest.java``) and .NET
    project dirs (``Foo.Tests/``).
    """
    original = list(PurePosixPath(path.replace("\\", "/")).parts)
    return original, [seg.lower() for seg in original]


def _words(segment: str) -> list[str]:
    """A lowercased directory segment's words (``e2e-tests`` -> e2e, tests)."""
    return [word for word in _SEGMENT_WORD_SEPARATORS.split(segment) if word]


def _is_support_anywhere_dir(segment: str) -> bool:
    return (
        segment in _SUPPORT_DIR_TOKENS_ANYWHERE
        or "".join(_words(segment)) in _SUPPORT_DIR_TOKENS_ANYWHERE
    )


def _in_support_anywhere_dir(
    segments: list[str], original: list[str], filename: str, package_root: PackageRootProbe | None
) -> bool:
    """Whether a directory that needs no test tree around it holds this file."""
    for i, seg in enumerate(segments):
        if _is_support_anywhere_dir(seg):
            return True
        if "".join(_words(seg)) in _SUPPORT_DIR_WORDS_UNLESS_PACKAGE and not _is_package_root(
            original[: i + 1], filename if i == len(segments) - 1 else "", package_root
        ):
            return True
    return _in_jvm_support_module(segments)


def _is_package_root(
    dir_parts: list[str], filename: str, package_root: PackageRootProbe | None
) -> bool:
    """Whether the directory *dir_parts* names is a package (see above).

    *filename* is the file being classified when it sits directly in that
    directory: a manifest there proves it without asking anyone.
    """
    if filename in _conventions().manifest_names:
        return True
    return package_root is not None and package_root("/".join(dir_parts))


def is_test_name(filename: str, language: str | None = None) -> bool:
    """Whether the filename alone marks a test (test_x.py, x_test.go, x.spec.ts)."""
    if not filename:
        return False
    rules = _conventions()
    lowered = filename.lower()
    ext = PurePosixPath(lowered).suffix
    if ext == ".test":
        return language == "tcl"
    if ext in rules.test_exts:
        return True
    if ext not in rules.source_exts:
        return False
    if ext in rules.exact_stem_exts and PurePosixPath(filename).stem in _TEST_EXACT_STEMS:
        return True
    stem = PurePosixPath(lowered).stem
    if (
        stem.startswith(rules.stem_prefixes)
        or stem.endswith(rules.stem_suffixes)
        or any(infix in lowered for infix in rules.infixes)
    ):
        return True
    original_stem = PurePosixPath(filename).stem
    camel_re = rules.camel_res.get(ext)
    if camel_re is not None and camel_re.search(original_stem) is not None:
        return True
    camel_prefix_re = rules.camel_prefix_res.get(ext)
    return camel_prefix_re is not None and camel_prefix_re.search(original_stem) is not None


def _is_story_file(filename: str) -> bool:
    path = PurePosixPath(filename)
    return (
        path.stem.endswith((".stories", ".story")) and path.suffix in _conventions().js_family_exts
    )


def is_storybook_path(path: str) -> bool:
    """Whether a path names a Storybook story or lives in its configuration directory."""
    _, parts = _parts(path)
    return bool(parts) and (".storybook" in parts[:-1] or _is_story_file(parts[-1]))


def _is_support_name(filename: str) -> bool:
    """Whether the filename marks test support (conftest.py, FooFixtures.java)."""
    if not filename:
        return False
    rules = _conventions()
    lowered = filename.lower()
    if PurePosixPath(lowered).stem in rules.support_stems or _is_support_compound(filename):
        return True
    if _is_story_file(lowered):
        return True
    camel_re = rules.support_camel_res.get(PurePosixPath(lowered).suffix)
    return camel_re is not None and camel_re.search(PurePosixPath(filename).stem) is not None


def _is_support_compound(filename: str) -> bool:
    """``x.test-harness.ts``: a test name (``test_utils.py``) stays a test."""
    lowered = PurePosixPath(filename.lower())
    words = _words(lowered.stem)
    return (
        len(words) >= 2
        and words[-2] == "test"
        and (
            words[-1] in _SUPPORT_NAME_WORDS
            or (words[-1] in _QUALIFIED_SUPPORT_NAME_WORDS and "." in lowered.stem)
        )
        and lowered.suffix in _conventions().source_exts
        and not is_test_name(filename)
    )


def _is_test_dir(
    segments: list[str],
    original: list[str],
    filename: str,
    language: str | None,
    package_root: PackageRootProbe | None = None,
) -> bool:
    """Whether any directory segment marks this path as sitting in a test tree."""
    return _has_test_segment(
        segments, original, filename, language, package_root
    ) or _has_test_layout(segments, original, _conventions().dir_suffixes)


def _tree_segments(
    segments: list[str], original: list[str], filename: str
) -> tuple[list[str], list[str]]:
    """*segments* with the folders that make no test tree for this file blanked.

    Those are the ``src/**/tests/`` folders a JS-family file ignores and the
    ``test/`` URL segments under a file-system router root. Blanked rather
    than dropped, so the layout rules keep their positions.
    """
    ext = PurePosixPath(filename.lower()).suffix
    js_family = ext in _conventions().js_family_exts
    src = segments.index(_SOURCE_TREE) if js_family and _SOURCE_TREE in segments else None
    router = _router_root_end(segments, filename, ext, js_family)
    if src is None and router is None:
        return segments, original
    keep = [
        not (src is not None and i > src and seg == _FEATURE_NAMED_TESTS_DIR)
        and not (router is not None and i >= router and seg in _ROUTER_URL_TEST_SEGMENTS)
        for i, seg in enumerate(segments)
    ]
    return (
        [seg if k else "" for seg, k in zip(segments, keep, strict=True)],
        [seg if k else "" for seg, k in zip(original, keep, strict=True)],
    )


def _router_root_end(segments: list[str], filename: str, ext: str, js_family: bool) -> int | None:
    """Where the URL segments start under the outermost router root that serves this file.

    Outermost, because a folder under a root is itself a URL segment even when
    it is named like a root: ``pages/test/app/page.tsx`` serves ``/test/app``.
    """
    for i in range(len(segments)):
        seg, above = segments[i], segments[i - 1] if i else ""
        if seg == "routes" and above == "src":
            served = filename.startswith("+")
        elif (seg == "routes" and above == "app") or (
            seg in ("api", "routes") and above == "server"
        ):
            served = js_family
        elif seg == "pages":
            served = js_family or ext in _PAGE_EXTS
        elif seg == "app":
            served = (js_family or ext == ".mdx") and PurePosixPath(
                filename.lower()
            ).stem in _NEXT_APP_ROUTE_STEMS
        else:
            continue
        if served:
            return i + 1
    return None


def _has_test_segment(
    segments: list[str],
    original: list[str],
    filename: str,
    language: str | None,
    package_root: PackageRootProbe | None = None,
) -> bool:
    """Whether one directory's own name says it holds tests."""
    rules = _conventions()
    # A path-only caller (``path_origin``) has no language: the extension
    # names it, so ``t/smoke/tasks.py`` reads as tests there as at ingestion.
    lang_tokens = (
        rules.lang_dir_tokens.get(language.lower(), frozenset())
        if language
        else rules.ext_dir_tokens.get(PurePosixPath(filename.lower()).suffix, frozenset())
    )
    # ``spec/`` needs corroboration from somewhere: the language declaring the
    # token, a test- or support-shaped filename, or a scaffolding dir beneath it
    # (``spec/support/helper.rb`` is RSpec whatever the filename says, and
    # path-only callers have no language to go on).
    corroborated = (
        is_test_name(filename, language)
        or _is_support_name(filename)
        or any(seg in _SUPPORT_DIR_TOKENS for seg in segments)
    )
    is_rust = filename.lower().endswith(".rs")
    return any(
        _is_test_segment(
            seg,
            orig,
            lang_tokens,
            corroborated,
            package_root=package_root,
            dir_parts=original[: i + 1],
            filename=filename if i == len(segments) - 1 else "",
            rust_crate_src=is_rust and segments[i + 1 : i + 2] == ["src"],
        )
        for i, (seg, orig) in enumerate(zip(segments, original, strict=True))
    )


def _is_tests_prefix_dir(seg: str) -> bool:
    """Whether a compound directory segment begins with 'tests', e.g. tests-build, tests-integration.

    Rust workspaces name test-harness crates ``tests-*`` with ``publish = false``.
    Ceiling: a published crate whose name begins with ``tests`` (e.g. a testing framework library)
    stays production via the package_root probe.
    """
    words = _words(seg)
    return bool(words) and len(words) >= 2 and words[0] == "tests"


def _is_tests_harness_dir(
    seg: str,
    orig: str,
    dir_parts: list[str] | None,
    filename: str,
    rust_crate_src: bool,
    package_root: PackageRootProbe | None,
) -> bool:
    if not (rust_crate_src and _is_tests_prefix_dir(seg)):
        return False
    return not _is_package_root(dir_parts or [orig], filename, package_root)


def _is_test_segment(
    seg: str,
    orig: str,
    lang_tokens: frozenset[str],
    corroborated: bool,
    package_root: PackageRootProbe | None = None,
    dir_parts: list[str] | None = None,
    filename: str = "",
    rust_crate_src: bool = False,
) -> bool:
    if _is_named_test_dir(seg):
        return True
    if _is_tests_harness_dir(seg, orig, dir_parts, filename, rust_crate_src, package_root):
        return True
    words = _words(seg)
    head = words[-1] if words else ""
    if head in _AMBIGUOUS_TEST_DIR_TOKENS and (head in lang_tokens or corroborated):
        return True
    return _CAMEL_TESTS_HEAD_RE.search(orig) is not None


def _is_named_test_dir(seg: str) -> bool:
    """Whether a directory's name alone says it holds tests (``tests``, ``e2e-tests``)."""
    words = _words(seg)
    return seg in _TEST_DIR_TOKENS or (bool(words) and words[-1] in _TEST_DIR_HEAD_WORDS)


def _has_test_layout(
    segments: list[str], original: list[str], dir_suffixes: tuple[str, ...]
) -> bool:
    """Whether the directories form a known test layout (``src/test/java``)."""
    rules = _conventions()
    return (
        _in_test_project(segments)
        or _in_test_suite_module(segments)
        or _in_separated_test_source_set(segments)
        or any(_contains_run(segments, needle) for needle in rules.dir_paths)
        or any(
            _has_wildcard_pair(segments, original, prefix_seg, camel_suffix)
            for prefix_seg, camel_suffix in rules.dir_wildcards
        )
        or any(_is_test_project_dir(seg, dir_suffixes) for seg in original)
    )


def _is_test_project_dir(seg: str, dir_suffixes: tuple[str, ...]) -> bool:
    """Whether a .NET project folder is named for tests: ``Foo.Tests/``, or a
    dotted name with a test word that is not last (``Quartz.Tests.Unit/``,
    ``Akka.Tests.Performance/``, ``Foo.Tests.Shared/``).

    Each word after the first dot must equal a suffix's word in its case, so
    ``Foo.Testing/`` (a shipped helper library) and ``Foo.Contest/`` stay
    production, and a lowercase dotted folder (an Eclipse bundle,
    ``org.foo.tests.model/``) reads only by its last word, as before.
    """
    return any(f".{word}" in dir_suffixes for word in seg.split(".")[1:])


def _in_test_project(segments: list[str]) -> bool:
    return any(
        seg in _TEST_PROJECT_CONTAINERS
        and segments[i + 2] == "src"
        and segments[i + 4] in _JVM_SOURCE_ROOTS
        for i, seg in enumerate(segments[:-4])
    )


def _in_test_suite_module(segments: list[str]) -> bool:
    return any(
        tuple(_words(seg)[-2:]) in _TEST_DIR_HEAD_PAIRS and "src" in segments[i + 1 :]
        for i, seg in enumerate(segments)
    )


def _in_separated_test_source_set(segments: list[str]) -> bool:
    """``src/integration-test/java``: a Gradle source set whose name ends in the
    word test, spelt with a separator. The camel form (``src/integrationTest``)
    is the registry's ``src/*Test`` wildcard. A JVM code root must sit below, so
    a JS or Python ``src/ab-test/`` feature folder stays production; ``resources``
    is not one here, because other ecosystems name folders that too, so the
    set's resources stay production. Ceiling: a production Gradle source set
    whose name ends in ``test`` (``src/ab-test/java``) reads as test, as
    ``src/abTest/java`` already does."""
    return any(
        segments[i] == "src"
        and len(words := _words(segments[i + 1])) > 1
        and words[-1] in ("test", "tests")
        and segments[i + 2] in _JVM_CODE_ROOTS
        for i in range(len(segments) - 2)
    )


def _contains_run(segments: list[str], needle: tuple[str, ...]) -> bool:
    span = len(needle)
    return any(tuple(segments[i : i + span]) == needle for i in range(len(segments) - span + 1))


def _has_wildcard_pair(
    segments: list[str], original: list[str], prefix_seg: str, camel_suffix: str
) -> bool:
    """``src/*Test``: a *prefix_seg* directly above a name ending in *camel_suffix*."""
    return any(
        segments[i] == prefix_seg
        and original[i + 1].endswith(camel_suffix)
        and len(original[i + 1]) > len(camel_suffix)
        for i in range(len(segments) - 1)
    )


def _classify(
    path: str,
    language: str | None,
    roots: PytestRoots | None = None,
    dotnet_projects: DotnetTestProjects | None = None,
    js_roots: JsTestRoots | None = None,
    phpunit_roots: PhpunitRoots | None = None,
    package_root: PackageRootProbe | None = None,
) -> str:
    """``"test"``, ``"support"``, or ``""`` for production code.

    With no repo context the answer depends only on the path, the language and
    the process-wide naming spec, so it is memoized: health detectors ask about
    the same few thousand paths tens of thousands of times a pass.
    """
    if (
        roots is None
        and dotnet_projects is None
        and js_roots is None
        and phpunit_roots is None
        and package_root is None
    ):
        return _classify_without_context(path, language)
    return _classify_with_context(
        path, language, roots, dotnet_projects, js_roots, phpunit_roots, package_root
    )


# Bounded so a long-lived server sees a fixed ceiling (~65k short keys); a
# larger repo only re-classifies the overflow.
@lru_cache(maxsize=65536)
def _classify_without_context(path: str, language: str | None) -> str:
    return _classify_with_context(path, language)


def _classify_with_context(
    path: str,
    language: str | None,
    roots: PytestRoots | None = None,
    dotnet_projects: DotnetTestProjects | None = None,
    js_roots: JsTestRoots | None = None,
    phpunit_roots: PhpunitRoots | None = None,
    package_root: PackageRootProbe | None = None,
) -> str:
    """The classification itself; see :func:`_classify`.

    One traversal, so the two public predicates cannot disagree with each other
    the way the copies they replace disagreed.
    """
    original, lowered = _parts(path)
    if not original:
        return ""
    filename = original[-1]
    segments, original_segments = lowered[:-1], original[:-1]

    # A name that says "support" settles it wherever the file sits: conftest.py
    # at the repo root is still a fixture plugin.
    if _is_support_name(filename):
        return "support"

    named_test = is_test_name(filename, language)

    # A scaffolding directory that needs no test tree around it settles the
    # question before the tree rules run, ``.github/`` included. A test-shaped
    # filename still wins, so ``testdata/build_test.go`` stays a test.
    if not named_test and _in_support_anywhere_dir(
        segments, original_segments, filename, package_root
    ):
        return "support"

    # ``.github/`` holds CI workflows, actions, issue templates and agent
    # instructions, so no directory there makes a test tree, however it is named
    # (``skills/unit-tests/SKILL.md``). Only a test-shaped source file counts:
    # the suite for a custom action's script is still a test.
    if _REPO_METADATA_DIR in segments:
        return "test" if named_test else ""

    # Check if a governing JS config collects this file
    js_collected = _js_collects(path, filename, js_roots)

    # A test name outside a test directory still needs pytest to collect it,
    # or PHPUnit config not to keep it out of collection.
    # A JS/TS source file collected by a governing config is a test even without
    # a test-shaped name or a test directory.
    needs_test_dir = (
        not (named_test or js_collected)
        or _pytest_skips(path, filename, roots)
        or _phpunit_skips(path, filename, phpunit_roots)
    )
    if (
        needs_test_dir
        and not _is_test_dir(
            *_tree_segments(segments, original_segments, filename),
            filename,
            language,
            package_root,
        )
        and not _dotnet_project_collects(path, filename, dotnet_projects)
    ):
        return ""

    # Inside test material. A test-shaped filename (or one a JS config collects)
    # wins; otherwise a scaffolding directory or support stem demotes it to support.
    if not (named_test or js_collected) and _is_support_in_test_tree(segments, filename):
        return "support"
    return "test"


def _in_jvm_support_module(segments: list[str]) -> bool:
    """Whether the file is in a shared test-helper module's main source set."""
    return any(
        segments[i + 1 : i + 3] == ["src", "main"]
        and segments[i + 3] in _JVM_SOURCE_ROOTS
        and len(words := _words(seg)) > 2
        and words[-2] == "test"
        and words[-1] in _JVM_SUPPORT_MODULE_WORDS
        for i, seg in enumerate(segments[:-3])
    )


def _is_support_in_test_tree(segments: list[str], filename: str) -> bool:
    """Whether a file already inside a test tree is scaffolding (``e2e/fixtures.ts``)."""
    return (
        any(seg in _SUPPORT_DIR_TOKENS for seg in segments)
        or PurePosixPath(filename.lower()).stem in _SUPPORT_STEMS_IN_TEST_TREE
    )


_JS_EXTENSIONS = frozenset({".ts", ".tsx", ".js", ".jsx", ".mts", ".cts", ".mjs", ".cjs"})


def _phpunit_skips(path: str, filename: str, roots: PhpunitRoots | None) -> bool:
    """Whether PHPUnit's config keeps a test-named PHP file out of collection."""
    return (
        roots is not None
        and PurePosixPath(filename).suffix.lower() == ".php"
        and roots.collects(path.replace("\\", "/")) is False
    )


def _dotnet_project_collects(
    path: str, filename: str, dotnet_projects: DotnetTestProjects | None
) -> bool:
    """Whether a .cs file is governed by a .NET test project."""
    return (
        dotnet_projects is not None
        and filename.lower().endswith(".cs")
        and dotnet_projects.collects(path) is True
    )


def _js_collects(path: str, filename: str, js_roots: JsTestRoots | None) -> bool:
    """Whether a governing Vitest or Jest config collects *path*."""
    return (
        js_roots is not None
        and PurePosixPath(filename).suffix.lower() in _JS_EXTENSIONS
        and js_roots.collects(path.replace("\\", "/")) is True
    )


def _pytest_skips(path: str, filename: str, roots: PytestRoots | None) -> bool:
    """Whether pytest's config keeps a test-named Python file out of collection."""
    return (
        roots is not None
        and PurePosixPath(filename).suffix.lower() == ".py"
        and roots.collects(path.replace("\\", "/")) is False
    )


def is_test_support_module(path: str) -> bool:
    """Test-tree code a runner never collects: Perl's ``t/lib/Helper.pm``.

    Ingestion still marks it test material; reach walks through it to the
    test that loads it, as through a Python helper.
    """
    from .ingestion.languages.registry import REGISTRY

    return PurePosixPath(path).suffix.lower() in REGISTRY.test_support_extensions()


def is_test_path(
    path: str,
    language: str | None = None,
    roots: PytestRoots | None = None,
    dotnet_projects: DotnetTestProjects | None = None,
    js_roots: JsTestRoots | None = None,
    phpunit_roots: PhpunitRoots | None = None,
    package_root: PackageRootProbe | None = None,
) -> bool:
    """Whether *path* is a test.

    Test *support* (``conftest.py``, ``tests/factories/user.py``) is
    deliberately not a test here - see :func:`is_test_support_path`. Pass
    *language* when it is known: it decides the ambiguous ``spec/``/``t/``
    cases, which are RSpec for Ruby and a Perl-style test tree for Python,
    and specification or miscellaneous folders for everything else. Pass
    *roots* or *js_roots* to consult test runner configs. Pass
    *dotnet_projects* to recognize C# files governed by a test project, and
    pass *phpunit_roots* to let PHPUnit's config overrule a test-shaped PHP name.
    """
    return (
        _classify(path, language, roots, dotnet_projects, js_roots, phpunit_roots, package_root)
        == "test"
    )


def is_test_support_path(
    path: str,
    language: str | None = None,
    roots: PytestRoots | None = None,
    dotnet_projects: DotnetTestProjects | None = None,
    js_roots: JsTestRoots | None = None,
    phpunit_roots: PhpunitRoots | None = None,
    package_root: PackageRootProbe | None = None,
) -> bool:
    """Whether *path* is test infrastructure rather than a test.

    ``conftest.py``, ``spec_helper.rb``, ``FooFixtures.java``, and the
    scaffolding directories inside a test tree (``tests/factories/user.py``).
    Never true at the same time as :func:`is_test_path`.
    """
    return (
        _classify(path, language, roots, dotnet_projects, js_roots, phpunit_roots, package_root)
        == "support"
    )


def is_test_related_path(
    path: str,
    language: str | None = None,
    roots: PytestRoots | None = None,
    dotnet_projects: DotnetTestProjects | None = None,
    js_roots: JsTestRoots | None = None,
    phpunit_roots: PhpunitRoots | None = None,
    package_root: PackageRootProbe | None = None,
) -> bool:
    """Whether *path* is a test **or** test support.

    This is what stamps ``FileInfo.is_test`` at ingestion, and what callers
    should use when they mean "not production code" - a refactoring detector
    skipping files, a health biomarker exempting them. Callers that rank or
    search should prefer :func:`is_test_path`, so fixtures stay findable.
    *package_root*, which answers whether a repo-relative directory holds a
    package manifest, keeps a shipped ``test-utils/`` package production.
    """
    return (
        _classify(path, language, roots, dotnet_projects, js_roots, phpunit_roots, package_root)
        != ""
    )


# Whole folder names only. Ceiling: a double beside product code
# (``mock_client.go``) is not seen; its name alone also fits product files.
_DOUBLE_DIRS: frozenset[str] = frozenset({"mock", "mocks", "fake", "fakes"})


def is_test_double_path(path: str) -> bool:
    """Whether *path* sits in a folder of test doubles, in a test tree or not.

    Apart from :func:`is_test_related_path`, which stamps ``is_test``: such a
    folder can ship with the product, but no product flow runs through it.
    """
    return not _DOUBLE_DIRS.isdisjoint(_parts(path)[1][:-1])


def in_test_tree(path: str, language: str | None = None) -> bool:
    """Whether a directory alone makes *path* test material, whatever its name.

    ``tests/x.py`` and ``src/__mocks__/api.ts`` are; ``core/test_selection.py``
    is test-shaped only by name. ``.github/`` makes no test tree, and neither
    does ``src/**/tests/`` for a JavaScript-family file.
    """
    original, lowered = _parts(path)
    segments = lowered[:-1]
    if not segments or _REPO_METADATA_DIR in segments:
        return False
    return any(_is_support_anywhere_dir(seg) for seg in segments) or _is_test_dir(
        *_tree_segments(segments, original[:-1], original[-1]), original[-1], language
    )


def is_unambiguous_test_path(path: str, language: str | None = None) -> bool:
    """Whether *path* is test material beyond a naming coincidence.

    For callers that *hide* something when the answer is yes, such as a
    contract break whose only callers are tests. A test-shaped filename alone
    does not qualify inside a ``src`` tree, where ``src/pkg/test_paths.py`` is a
    production module named for what it does. It needs a test directory
    (``tests/``, ``__tests__/``, ``src/test/java``) or to sit outside ``src``.
    Ambiguous paths read as production, so the doubt surfaces the finding.
    """
    if not is_test_related_path(path, language):
        return False
    original, lowered = _parts(path)
    if _is_test_dir(lowered[:-1], original[:-1], original[-1], language):
        return True
    return "src" not in lowered[:-1]


def is_skippable_test_path(path: str) -> bool:
    """Whether a scan that drops test material should drop *path*.

    For callers that skip files outright, such as contract extraction, where a
    wrong yes silently loses a real contract. Stricter than
    :func:`is_test_related_path` in three ways:

    - A non-source file (``openapi.yaml``, ``api.proto``) counts only inside a
      named test tree (``tests/``, ``e2e/``, ``src/test/java``, ``Foo.Tests/``):
      not under ``spec/``, ``testdata/``, ``Foo.Specs/`` or ``LoadTests/``.
    - A source file needs a named test tree, a test or support filename, or a
      ``__mocks__``-style dir; a PascalCase ``LoadTests/`` folder is not enough.
    - Under ``src``, a Python test-shaped name alone does not count
      (``src/api/test_routes.py``), as in :func:`is_unambiguous_test_path`;
      other toolchains' names (``client.test.ts``, ``FooTest.kt``) still do.
    """
    if not is_test_related_path(path):
        return False
    original, lowered = _parts(path)
    filename, segments = original[-1], lowered[:-1]
    rules = _conventions()
    if any(_is_named_test_dir(seg) for seg in segments) or _has_test_layout(
        segments, original[:-1], rules.unambiguous_dir_suffixes
    ):
        return True
    ext = PurePosixPath(filename.lower()).suffix
    if ext not in rules.source_exts:
        return False
    if _is_support_name(filename) or any(_is_support_anywhere_dir(seg) for seg in segments):
        return True
    return is_test_name(filename) and (ext != ".py" or "src" not in segments)


def is_test_to_production_pair(
    code_path: str, partner_path: str, *, code_language: str | None = None
) -> bool:
    """Whether exactly one of the two paths is test material.

    A test and the code it covers are supposed to change together, so a signal
    derived from history has nothing to say about such a pair. *partner_path*
    takes no language because callers reach this from a bare path recorded
    against another file, with no node to read a stored flag from.
    """
    return is_test_related_path(code_path, code_language) ^ is_test_related_path(partner_path)


#: The suffixes pytest-cov's ``--cov-context=test`` adds, one context per phase.
_TEST_PHASES = ("|setup", "|run", "|teardown")

# Extensions that make a test-id prefix a source path rather than a bare suite name.
_TEST_ID_FILE_EXTS = (".py", ".ts", ".tsx", ".js", ".jsx", ".go", ".rb", ".java", ".scala")


def nodeid_without_phase(test_id: str) -> str:
    """*test_id* without the ``|setup`` / ``|run`` / ``|teardown`` pytest-cov adds.

    The three phases are one test: fixture setup and teardown lines are what
    that test exercised.
    """
    for phase in _TEST_PHASES:
        if test_id.endswith(phase):
            return test_id[: -len(phase)]
    return test_id


def nodeid_test_file(test_id: str) -> str | None:
    """The path a test id names before ``::``, or ``None`` for a bare suite name.

    ``tests/test_x.py::Class::test|run`` gives ``tests/test_x.py``; an lcov
    ``TN:`` label with no path in it gives ``None``.
    """
    head = test_id.split("::", 1)[0].split("|", 1)[0].strip()
    if not head:
        return None
    looks_pathy = "/" in head or "\\" in head or head.endswith(_TEST_ID_FILE_EXTS)
    return head if looks_pathy else None


def nodeid_without_params(test_id: str) -> str:
    """*test_id* without the parameter id of a parametrized test.

    ``tests/test_x.py::TestC::test_f[1-a]`` gives ``tests/test_x.py::TestC::test_f``,
    the test function's symbol id. Only the part after the file is cut, so a
    path with brackets (``app/[id]/page.test.ts``) keeps them; a name holds no
    ``[``, so whatever the parameter id holds (``::`` included) goes with it.
    """
    head, sep, rest = test_id.partition("::")
    if not sep:
        return test_id
    return f"{head}::{rest.partition('[')[0]}"


def nodeid_function(test_id: str) -> str:
    """The test function a ``path::qualname`` test id names, as its id after the file.

    Parameters are cut (:func:`nodeid_without_params`) and so is a JVM runner's
    argument list: ``CartTest.java::CartTest::adds(int)[1]`` gives
    ``CartTest::adds``. Empty when the id names no function after its file.
    """
    _, _, local = nodeid_without_params(test_id).partition("::")
    return local.partition("(")[0]


def dotted_module_paths(dotted: str, *, min_parts: int = 1) -> list[tuple[str, tuple[str, ...]]]:
    """Where a dotted test name may live: ``(module path, names after it)``, longest first.

    A runner that names a test by module rather than by file (coverage.py
    dynamic contexts, JUnit XML ``classname``) writes ``tests.unit.test_x.TestC``.
    Each split gives a module path without its extension (``tests/unit/test_x``)
    and the names that follow it (``("TestC",)``); the caller keeps the first
    one that names a file it knows. Splits of fewer than *min_parts* parts are
    left out, and a name with a part that is not an identifier gives none.
    """
    parts = [p for p in dotted.split(".") if p]
    if len(parts) < min_parts or not all(p.isidentifier() for p in parts):
        return []
    return [
        ("/".join(parts[:k]), tuple(parts[k:]))
        for k in range(len(parts), max(min_parts, 1) - 1, -1)
    ]


def _without_extension(path: str) -> str:
    head, slash, name = path.rpartition("/")
    return head + slash + (name.rpartition(".")[0] or name)


def files_by_stem(paths: Collection[str]) -> dict[str, list[str]]:
    """*paths* keyed by their file name without its extension, for :func:`dotted_name_file`."""
    out: dict[str, list[str]] = {}
    for path in paths:
        out.setdefault(_without_extension(path).rpartition("/")[2], []).append(path)
    return out


def dotted_name_file(
    dotted: str, by_stem: dict[str, list[str]]
) -> tuple[str, tuple[str, ...]] | None:
    """The file a dotted test name lives in, and the names inside it, as its symbol ids read.

    The longest module path that is the tail of one file of *by_stem*
    (:func:`files_by_stem`) wins. A Python file is a module, so the names are
    the ones after it: ``tests.test_x.TestC`` gives ``("TestC",)``. Any other
    file is named for the class it declares, which leads the names:
    ``com.acme.CartTest$Totals`` and ``.../com/acme/CartTest.java`` give
    ``("CartTest", "Totals")``. A module path two files end with is refused
    (``None``), never guessed, as is a name that leads to no file.
    """
    for module, rest in dotted_module_paths(dotted.replace("$", ".")):
        hits = [
            path
            for path in by_stem.get(module.rpartition("/")[2], ())
            if (stem := _without_extension(path)) == module or stem.endswith("/" + module)
        ]
        if len(hits) > 1:
            return None
        if hits:
            path = hits[0]
            return path, rest if path.endswith(".py") else (module.rpartition("/")[2], *rest)
    return None


_PASCAL_UNIT_SUFFIXES = frozenset({".pas", ".pp", ".dpr", ".dpk", ".lpr"})

# JVM, .NET, PHPUnit, XCTest and Hspec tests are a PascalCase class or module
# named for the one under test.
_CLASS_TEST_SUFFIXES: dict[str, tuple[str, ...]] = {
    ".java": ("Test", "Tests", "IT"),
    ".cs": ("Test", "Tests"),
    ".vb": ("Test", "Tests"),
    ".kt": ("Test", "Tests", "Spec"),
    ".scala": ("Spec", "Suite", "Test"),
    ".php": ("Test",),
    ".swift": ("Test", "Tests"),
    ".m": ("Test", "Tests"),
    ".mm": ("Test", "Tests"),
    ".hs": ("Spec",),
    # Apex names are case-insensitive and the corpora write all of these.
    ".cls": ("Test", "Tests", "_Test", "_Tests", "_TEST"),
    # A Rust unit-test module in its own file: ``parser_tests.rs``.
    ".rs": ("_tests",),
}


_JS_TEST_TAILS = (
    ".test.ts",
    ".test.tsx",
    ".test.js",
    ".test.jsx",
    ".test.mjs",
    ".test.cjs",
    ".test.mts",
    ".test.cts",
    ".spec.ts",
    ".spec.tsx",
    ".spec.js",
    ".spec.jsx",
    ".spec.mjs",
    ".spec.cjs",
    ".spec.mts",
    ".spec.cts",
)


def _paired_affixes(p: PurePath) -> list[tuple[str, str]]:
    """``(before the stem, after the stem)`` of every conventional test name for *p*.

    The ``.test.ts`` family is for JS-family files only: ``constants.test.ts``
    does not test ``constants.py``.
    """
    test_suffix = ".exs" if p.suffix == ".ex" else p.suffix
    js_tails = _JS_TEST_TAILS if p.suffix.lower() in _conventions().js_family_exts else ()
    return [
        ("test_", test_suffix),
        ("", f"_test{test_suffix}"),
        ("", f"_spec{test_suffix}"),
        *(("", tail) for tail in js_tails),
        *(("", f"{suffix}{p.suffix}") for suffix in _CLASS_TEST_SUFFIXES.get(p.suffix, ())),
    ]


def can_pair_as_test(path: str, known_tests: Collection[str] = ()) -> bool:
    """Whether *path* can participate in a test-name lookup before dropping its directory.

    Java's short IT suffix also ends production names like AUDIT. Require
    a known test or a path the Java conventions recognize, so an acronym
    like APIIT still pairs in a test source tree.
    """
    return not path.endswith("IT.java") or path in known_tests or is_test_path(path)


def paired_test_names(rel_path: str) -> frozenset[str]:
    """Filenames a test for *rel_path* would conventionally carry, any directory."""
    p = PurePath(rel_path)
    stem = p.stem
    names = {f"{head}{stem}{tail}" for head, tail in _paired_affixes(p)}
    if p.suffix.lower() in _PASCAL_UNIT_SUFFIXES:
        # Delphi pairs ``uFoo.pas`` with a ``TestFoo.dpr`` program; only a
        # lowercase ``u`` is the unit prefix (``Utils.pas`` keeps its U).
        names.add(f"Test{stem[1:] if stem[:1] == 'u' else stem}.dpr")
    return frozenset(names)


# What may start the qualifier after a stem: ``_golden``, ``.retry``, ``-cli``.
# A capital may too, before a PascalCase tail (``LoaderRetryTest.java``).
_QUALIFIER_SEPARATORS = "._-"


def qualified_test_leads(rel_path: str) -> frozenset[str]:
    """What a test name for *rel_path* starts with before any qualifier:
    ``loader`` and ``test_loader`` for ``loader.py``."""
    p = PurePath(rel_path)
    return frozenset(f"{head}{p.stem}" for head, _ in _paired_affixes(p))


def qualifier_cuts(test_name: str) -> frozenset[str]:
    """The starts of *test_name* a qualifier may follow. The lead
    (:func:`qualified_test_leads`) of every file *test_name* qualifies is one."""
    return frozenset(
        test_name[:i]
        for i in range(1, len(test_name))
        if test_name[i] in _QUALIFIER_SEPARATORS or test_name[i].isupper()
    )


def _qualified_name(test_name: str, rel_path: str) -> bool:
    """*test_name* is a paired name for *rel_path* with a qualifier after the stem."""
    p = PurePath(rel_path)
    for head, tail in _paired_affixes(p):
        lead = f"{head}{p.stem}"
        if len(test_name) <= len(lead) + len(tail) + 1:
            continue
        if not (test_name.startswith(lead) and test_name.endswith(tail)):
            continue
        middle = test_name[len(lead) : len(test_name) - len(tail)]
        if middle[0] in _QUALIFIER_SEPARATORS or (middle[0].isupper() and tail[:1].isupper()):
            return True
    return False


def names_test_for(test_path: str, rel_path: str, siblings: Collection[str] = ()) -> bool:
    """Whether *test_path* is named for *rel_path*: a paired name, or one with a
    qualifier after the stem (``test_loader_golden.py``, ``loader.retry.test.ts``,
    ``loader_retry_test.go``, ``LoaderRetryTest.java``).

    *siblings* are the other files in *rel_path*'s directory. A qualified name
    one of them claims is that file's test: ``test_foo_bar.py`` is for
    ``foo_bar.py``, not ``foo.py``, and ``foo.config.test.ts`` for ``foo.config.ts``.
    """
    if not can_pair_as_test(test_path):
        return False
    name = PurePath(test_path).name
    if name in paired_test_names(rel_path):
        return True
    if not _qualified_name(name, rel_path):
        return False
    own = len(PurePath(rel_path).stem)
    return not any(
        name in paired_test_names(other)
        or (len(PurePath(other).stem) > own and _qualified_name(name, other))
        for other in siblings
        if other != rel_path
    )
