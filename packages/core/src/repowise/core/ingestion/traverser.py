"""File traversal for the repowise ingestion pipeline.

FileTraverser walks a repository tree and yields FileInfo objects for each
source file that should be documented.  It respects:
  1. .gitignore  (via pathspec): the repo-root file plus any nested
     .gitignore in subdirectories (git reads one per directory, so does this)
  2. .repowiseIgnore (same syntax, user overrides), root and per-directory
  3. A hardcoded blocklist of dirs / file patterns
  4. Binary file detection
  5. File-size limit
  6. Generated-file detection (header markers + filename suffixes)
  7. Repowise's own output (``owned_paths``), so a re-run never indexes what
     init and its editor setup wrote

It also detects monorepo structure and returns a RepoStructure.
"""

from __future__ import annotations

import configparser
import errno
import functools
import hashlib
import os
import re
import stat as stat_mode
import sys
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

import pathspec
import structlog
from pathspec.patterns.gitwildmatch import GitWildMatchPattern, GitWildMatchPatternError

from ..code_origin import CONTENT_TEST_SUFFIXES, declares_test, is_generated_header
from ..config_text import load_toml
from ..dotnet_test_projects import DotnetTestProjects, read_dotnet_test_projects
from ..entry_candidacy import (
    APPLICATION_MAIN_LANGUAGES,
    PROGRAM_START_SOURCE_LANGUAGES,
    SHALLOW_ENTRY_DEPTH,
    boots_application,
    conventional_entry_stems,
    declared_program_start,
    entry_point_depth,
    is_header,
    not_an_execution_start,
)
from ..file_threads import map_files
from ..fs_walk import (
    INDEX_BLOCKED_DIRS,
    UNITY_STATE_DIR_NAMES,
    UnlistableDirectoryError,
    is_unity_state_dir,
    walk_repo,
)
from ..fsutils import link_leaves
from ..js_test_roots import JS_TEST_CONFIG_NAMES, JsTestRoots, js_test_config, js_test_roots
from ..owned_paths import MANAGED_FILES, OWNED_PATTERNS, only_repowise_differs
from ..phpunit_roots import (
    PHPUNIT_CONFIG_NAMES,
    PhpunitConfigUnreadableError,
    PhpunitRoots,
    parse_phpunit_options,
    phpunit_roots,
)
from ..pytest_roots import (
    PYTEST_CONFIG_NAMES,
    PytestRoots,
    parse_pytest_options,
    pytest_options,
    pytest_roots,
)
from ..support_paths import TEMPLATE_EXTENSIONS, is_doc_or_config_path
from ..test_paths import is_test_related_path
from .cobol.source import is_cobol_dclgen
from .languages.registry import REGISTRY as _LANG_REGISTRY
from .languages.specs.aura import is_aura_markup_path
from .languages.specs.cpp import INCLUDE_FRAGMENT_EXTENSIONS
from .languages.specs.salesforce_flow import is_legacy_flow_path
from .models import (
    EXTENSION_TO_LANGUAGE,
    NAME_SUFFIX_TO_LANGUAGE,
    SPECIAL_FILENAMES,
    FileInfo,
    LanguageTag,
    PackageInfo,
    RepoStructure,
)
from .ts_declarations import DECLARATION_SUFFIXES

if TYPE_CHECKING:
    from .file_records import FileRecords

# ---------------------------------------------------------------------------
# Traversal statistics
# ---------------------------------------------------------------------------


class _OversizeSkip(NamedTuple):
    """Outcome of the second-tier size check.

    ``is_source`` is what decides whether the skip is worth telling the user
    about: a dropped 12 MB video is noise, a dropped 600 KB module is the bug
    this type exists to surface.
    """

    reason: str
    is_source: bool


class SkippedSourceFile(NamedTuple):
    """A parseable file dropped on size, or a document whose Markdown is too large.

    Carried as a record rather than folded into ``skipped_oversized`` because
    the count alone is what let this hide: "39 oversized" reads as lockfiles
    and images, so nobody looks, and a dropped entry point is indistinguishable
    from a dropped video. The path is the actionable part, and ``reason``
    separates "genuinely too big to parse" from "we think this is minified",
    which are different user actions.
    """

    path: str
    size_kb: int
    # "over_max_size" | "minified" | "unreadable" | "extracted_over_max_size"
    # | "no_parser_over_max_size"
    reason: str


class _DirIgnore(NamedTuple):
    """One directory's nested ignore rules.

    Kept apart because they differ in authority: git never ignores a tracked
    file, so a ``.gitignore`` rule yields to the tracked set while a
    ``.repowiseIgnore`` rule is the user's own exclusion and always applies.
    """

    gitignore: pathspec.PathSpec
    extra: pathspec.PathSpec
    reincluded: tuple[re.Pattern[str], ...] = ()


class _TrackedPaths(NamedTuple):
    """What git tracks under the root: files, and every directory holding one."""

    files: frozenset[str]
    dirs: frozenset[str]


@dataclass
class TraversalStats:
    """Counts collected during file traversal, broken down by skip reason."""

    total_paths_walked: int = 0
    included: int = 0
    skipped_gitignore: int = 0
    skipped_blocked_extension: int = 0
    skipped_oversized: int = 0
    skipped_binary: int = 0
    skipped_generated: int = 0
    skipped_extra_ignore: int = 0
    skipped_extra_exclude: int = 0
    skipped_blocked_pattern: int = 0
    skipped_unknown_language: int = 0
    skipped_dir_ignore: int = 0
    skipped_repowise_output: int = 0
    skipped_submodule: int = 0
    skipped_nested_repo: int = 0
    skipped_outside_link: int = 0
    unlistable_dirs: list[str] = field(default_factory=list)
    """Repo-relative folders git tracks nothing in that could not be listed."""
    lang_counts: dict[str, int] = field(default_factory=dict)
    listed: int | None = 0
    """:meth:`FileTraverser.listing` as this walk took it, each file from before it
    was read. None when a later listing could not vouch for what the walk read."""
    nested_repo_paths: list[str] = field(default_factory=list)
    """Repo-relative paths of the nested git repos behind ``skipped_nested_repo``.

    The counter alone cannot say *which* directories are separate checkouts,
    which is what makes the fact actionable ("run git from inside them"). Capped
    at :data:`_MAX_NESTED_REPO_PATHS` — a memory bound on a pathological tree,
    not a threshold: the count stays exact either way.
    """
    nested_repo_paths_truncated: bool = False
    """True once the cap above dropped a name, so a reader can say "at least"."""
    skipped_source_files: list[SkippedSourceFile] = field(default_factory=list)
    """Parseable source files dropped on size — the subset worth naming.

    Uncapped, like :attr:`generated_files`: one short record per dropped file,
    and the skipped-files report has to name every one of them.
    """
    oversized_unparsed_files: list[SkippedSourceFile] = field(default_factory=list)
    """Files with no parser dropped on size (fixtures, dumps, media).

    Kept off :attr:`skipped_source_files`: those are named on the console and
    read by dead-code analysis, and a 40 MB fixture belongs in neither. Only
    the skipped-files report lists these.
    """
    unknown_language_files: list[SkippedSourceFile] = field(default_factory=list)
    """Reference-bearing files dropped for having no language spec.

    Kept apart from :attr:`skipped_source_files` rather than folded into it:
    that list is rendered to the user file by file during ingestion, where
    naming every unparsed `.rst` would bury the one dropped entry point it was
    built to surface. So this list is fed to the dead-code analyzer and
    deliberately not to that report.
    """
    unknown_language_files_truncated: bool = False
    """True once the cap above dropped a name, so a reader can say "at least"."""
    unindexed_submodules: list[dict[str, str]] = field(default_factory=list)
    """``{"path", "url"}`` of each ``.gitmodules`` entry this walk skipped.

    Empty when submodules are included. Persisted on the repository row so
    the MCP tools can say a submodule path is unindexed, not absent.
    """
    generated_files: list[str] = field(default_factory=list)
    """Paths behind ``skipped_generated``, so the index scope can name them.

    Uncapped: one short string per dropped file, bounded by the tree the
    traverser already holds a record of, and a capped list filled by parallel
    workers would name a different subset on every run.
    """

    outside_links: list[str] = field(default_factory=list)
    """Paths behind ``skipped_outside_link``: links to something outside the root.

    Uncapped, like ``generated_files``. An update reads it to drop the rows of a
    file that is on disk and in git, yet no part of the repository.
    """

    template_files: list[str] = field(default_factory=list)
    """Page and text templates no grammar reads (``_TEMPLATE_EXTENSIONS``).

    Uncapped, for the reason ``generated_files`` is, and kept out of the capped
    list above, which a repo full of ``.xml`` or ``.properties`` fills.
    """

    cython_files: list[str] = field(default_factory=list)
    """Cython sources (``CYTHON_EXTENSIONS``), uncapped and kept apart as ``template_files`` is."""

    repo_read_files: list[str] = field(default_factory=list)
    """Files no grammar reads that a later read of the repository takes
    (``REPO_READ_EXTENSIONS``), so it need not walk the tree again for them.

    Uncapped: a dropped name would be a file that read misses. In no order.
    """

    def unindexed_source_files(self) -> list[tuple[str, str]]:
        """``(path, reason)`` for each dropped file the dead-code analyzer reads.

        Without them it cannot tell "nothing uses this" from "its user was
        never read" (#1237). Generated files count too: they are skipped for
        being generated, not for naming nothing, so a header function called
        only from a jnigen ``.c`` is used. Sorted, so a read budget that runs
        out skips the same files every run. Templates come first, so that
        budget never runs out before them, and Cython last, so that it takes
        none from the others.
        """
        return [
            *((path, TEMPLATE_REASON) for path in sorted(self.template_files)),
            *(
                (s.path, s.reason)
                for s in sorted(
                    (*self.skipped_source_files, *self.unknown_language_files),
                    key=lambda s: s.path,
                )
            ),
            *((path, "generated") for path in sorted(self.generated_files)),
            *((path, "unknown_language") for path in sorted(self.cython_files)),
        ]


log = structlog.get_logger(__name__)

#: The root/per-directory ignore file, gitignore syntax.
REPOWISE_IGNORE_FILENAME = ".repowiseIgnore"

#: The :meth:`TraversalStats.unindexed_source_files` reason of a template.
TEMPLATE_REASON = "template"

#: ``os.walk`` does not enter a symlinked folder, but it does enter a Windows junction.
_WALK_ENTERS_JUNCTIONS = sys.platform == "win32"

#: Cap on the nested-repo names retained in :class:`TraversalStats`.
_MAX_NESTED_REPO_PATHS = 50

#: Cap on the unknown-language records retained in :class:`TraversalStats`.
#: Larger than the one above because this list is machine-read, not printed.
_MAX_UNKNOWN_LANGUAGE_PATHS = 500

#: Cython sources: Python code and C headers used from them have no other user in sight.
CYTHON_EXTENSIONS: frozenset[str] = frozenset({".pxd", ".pxi", ".pyx"})

#: Unparsed formats whose job is to name code (doc includes, API dumps,
#: markup that binds handlers), so a symbol named in one is reached from
#: outside the index. An allowlist: most unparsed files name no code at all,
#: and matching names against them would suppress findings on coincidence.
#: Only extensions with no language spec belong here.
_REFERENCE_BEARING_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".api",  # also matches Kotlin's .klib.api
        ".asm",  # assembly that calls or defines C/C++ symbols by name
        ".def",  # a Windows module-definition file's EXPORTS list
        ".s",  # .s and .S, matched lowercased
        ".properties",
        ".rst",
        ".topic",
        ".xml",
        ".tld",  # a JSP tag library names its tag classes
    }
)

#: Unparsed formats a later read of the repository takes. For statement sites
#: (``workspace/statement_sites.py``): build files, JPA mappings, Spring settings,
#: Prisma schemas and ``go.mod``. For contracts: .NET project files, and a ``.ts``
#: file whose content says it is no TypeScript.
REPO_READ_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".csproj",
        ".fsproj",
        ".gradle",
        ".groovy",
        ".mod",
        ".prisma",
        ".properties",
        ".ts",
        ".vbproj",
        ".xml",
    }
)

#: Page and text templates no grammar reads. One names the scripts, exports and
#: classes it uses (``import { start } from "${url}/js/login.js"``), so it is
#: reference-bearing too. HTML, Razor, PHP and Vue have language specs and are
#: read as source.
_TEMPLATE_EXTENSIONS: frozenset[str] = TEMPLATE_EXTENSIONS | {
    ".eex",
    ".erb",
    ".ftl",
    ".ftlh",
    ".gohtml",
    ".gsp",
    ".haml",
    ".handlebars",
    ".heex",
    ".jade",
    ".jelly",
    ".jsp",
    ".jspf",
    ".jspx",
    ".jte",
    ".leex",
    ".liquid",
    ".phtml",
    ".pug",
    ".slim",
    ".tag",
    ".twig",
    ".vm",
    ".xhtml",  # Jakarta Faces (Facelets) pages
}

# ---------------------------------------------------------------------------
# Blocklists
# ---------------------------------------------------------------------------

# The default directory policy is owned by fs_walk: never-source dirs plus
# the dirs the index skips on purpose (vendor, fixtures, conftest). Test dirs
# (tests/, spec/, __tests__/, e2e/) are indexed on purpose and tagged is_test
# via is_test_related_path(). Repowise's own state (.repowise) is in the
# never-source set: it changes between init and update, so indexing it would
# make the two graphs diverge.
_BLOCKED_DIRS: frozenset[str] = INDEX_BLOCKED_DIRS

_BLOCKED_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".pyc",
        ".pyo",
        ".pyd",
        ".so",
        ".dll",
        ".dylib",
        ".exe",
        ".o",
        ".a",
        ".wasm",
        # Engine and content-tool assets, skipped before binary sniffing.
        # Unity's are YAML text the sniff would keep.
        ".meta",
        ".prefab",
        ".unity",
        ".asset",
        ".mat",
        ".anim",
        ".controller",
        # Unreal packages, cooked containers and bulk data.
        ".uasset",
        ".umap",
        ".upk",
        ".udk",
        ".ubulk",
        ".uexp",
        ".utoc",
        ".ucas",
        ".pak",
        # Binary art, audio and video sources and middleware banks.
        ".blend",
        ".psd",
        ".tga",
        ".dds",
        ".ktx",
        ".wav",
        ".bank",
        ".bnk",
        ".wem",
        ".bk2",
    }
)

_BLOCKED_FILENAME_PATTERNS: list[str] = [
    "*.min.js",
    "*.min.css",
    "package-lock.json",
    "yarn.lock",
    "pnpm-lock.yaml",
    "go.sum",
    "Cargo.lock",
    "poetry.lock",
    "uv.lock",
    "*.lock",
]

#: ``_BLOCKED_FILENAME_PATTERNS`` compiled once. Matched against a bare
#: filename, so it is equally usable from :func:`is_candidate_source_path`.
_BLOCKED_FILENAME_SPEC: pathspec.PathSpec = pathspec.PathSpec.from_lines(
    "gitwildmatch", _BLOCKED_FILENAME_PATTERNS
)

#: Paths repowise writes whole, and the shared files it writes into.
_OWNED_SPEC: pathspec.PathSpec = pathspec.PathSpec.from_lines("gitwildmatch", OWNED_PATTERNS)
_MANAGED_FILES: frozenset[str] = frozenset(MANAGED_FILES)

_GENERATED_SUFFIXES: tuple[str, ...] = tuple(_LANG_REGISTRY.generated_suffixes())

# Package-root manifests for monorepo detection, from the language registry.
# Exact names only: a .NET project (``*.csproj``) is a package root for module
# attribution but not a monorepo package, which reads a manifest by its name.
_MANIFEST_FILES: frozenset[str] = _LANG_REGISTRY.package_manifest_filenames()


# Entry-point evidence from the registry: exact filenames, "*"-prefixed
# filename suffixes, and the union of the flag stems with the ranking stems.
# ``index`` counts as evidence here though the ranker treats it as glue;
# ``not_an_execution_start`` drops the deep ones. A language's own flag stems
# count for that language only (``entry`` for JS and TS bundlers).
@functools.cache
def _entry_point_stems(language: str) -> frozenset[str]:
    return _LANG_REGISTRY.entry_flag_stems(language) | conventional_entry_stems()


_ENTRY_POINT_NAMES: frozenset[str] = frozenset(
    p for p in _LANG_REGISTRY.entry_point_names() if not p.startswith("*")
)

_ENTRY_POINT_NAME_SUFFIXES: tuple[str, ...] = tuple(
    sorted(p[1:] for p in _LANG_REGISTRY.entry_point_names() if p.startswith("*"))
)

# Size limit for files with no parser (lockfiles, fixtures, media), where
# size is the only signal.
_DEFAULT_MAX_FILE_SIZE_BYTES: int = 500 * 1024  # 500 KB

# Ceiling for files parsed concurrently in the worker pool, bounding the pool's
# memory budget (tree-sitter peaks at roughly 95 MB of RSS per MB of source,
# times up to 8 workers, so 2 MB bounds the pool at about 1.8 GB).
_SOURCE_POOL_MAX_FILE_SIZE_BYTES: int = 2 * 1024 * 1024  # 2 MB

# Hard ceiling for files a parser can read serially on their own, so a repo's largest
# hand-written modules (Swift views, Kotlin screens, Java activities) are still
# indexed (#1237, #5280). Above this ceiling, skip as over_max_size.
_SOURCE_MAX_FILE_SIZE_BYTES: int = 8 * 1024 * 1024  # 8 MB

# Mean line length that marks a minified bundle: hand-written source runs
# 25-60 bytes per line, minified JavaScript 1,200+.
_MINIFIED_MEAN_LINE_BYTES: int = 200

# A minified bundle has no newlines to find, so the head answers as well as
# the whole file.
_MINIFIED_SAMPLE_BYTES: int = 256 * 1024

# Languages with no AST parsing, so generated-marker sniffing buys nothing.
_SKIP_GENERATED_CHECK: frozenset[str] = _LANG_REGISTRY.unparseable_data_languages()

#: Names build and report tools write to that are also ordinary package names
#: (``analysis/coverage/``, coverage.py's own ``coverage/``, a Go ``build``
#: package, a ``build`` route). Pruned unless the directory itself holds a
#: hand-written source file: output roots hold bundles, objects and reports
#: directly and keep any copied source a level deeper (``build/lib/``,
#: ``target/generated-sources/``). Ceiling: a package holding only JavaScript
#: or C directly, or whose files all sit in subdirectories, stays pruned, and
#: no ignore file can re-include a pruned directory yet. A ``package.json`` is
#: no evidence: bundlers write one beside their output.
_OUTPUT_DIR_NAMES: frozenset[str] = frozenset({"build", "coverage", "dist", "target"})

#: Languages a build or report writes (bundles, generated C, HTML reports),
#: so their files are no evidence that an output-named directory is source.
_EMITTED_LANGUAGES: frozenset[str] = _SKIP_GENERATED_CHECK | {
    "c",
    "cpp",
    "javascript",
    "objectivec",
}

#: Filename endings a compiler emits in otherwise hand-written languages.
_EMITTED_SUFFIXES: tuple[str, ...] = (
    *DECLARATION_SUFFIXES,
    ".qmltypes",
    *_GENERATED_SUFFIXES,
)


def _cargo_is_published(manifest_path: Path) -> bool:
    """Whether a Cargo.toml declares the crate published (not publish = false or [])."""
    import tomllib

    from repowise.core.analysis.published_packages import cargo_manifest_publishes

    try:
        data = tomllib.loads(manifest_path.read_text(encoding="utf-8", errors="ignore"))
        if "package" not in data:
            return True
        return cargo_manifest_publishes(data)
    except Exception:
        return False


class FileTraverser:
    """Traverse a repository and yield FileInfo for each documentable file.

    Args:
        repo_root: Absolute path to the repository root.
        max_file_size_kb: Skip files larger than this *when nothing can parse
            them* (lockfiles, changelogs, JSON fixtures, images, video).
            Default: 500 KB. Files whose language has an AST parser are bounded
            instead by :data:`_SOURCE_MAX_FILE_SIZE_BYTES`, a memory budget
            this argument cannot raise.
        extra_ignore_filename: Name of an additional gitignore-syntax file.
            Defaults to ``.repowiseIgnore``.
        extra_exclude_patterns: Additional gitignore-style patterns to exclude
            (from CLI ``--exclude`` flags or ``.repowise/config.yaml exclude_patterns``).
        include_submodules: When False (default), directories listed in
            ``.gitmodules`` are skipped during traversal.
        include_nested_repos: When False (default), any subdirectory that is
            itself a git repository (contains a ``.git`` directory or file)
            is treated as a hard traversal boundary and skipped.  This
            matches the workspace scanner's behaviour: nested git repos are
            independent units, not part of the parent repo's working tree.
            Without this, a parent repo that physically contains sibling
            repos (common when a workspace root is itself versioned) would
            be walked end-to-end, pulling in hundreds of thousands of files
            that belong to the nested repos.
        keep_unparsed: Extensions yielded (as language ``unknown``) although no
            language parses them, for a caller reading their text itself: the
            contract walk reads ``schema.prisma``. The index never passes it.
        unparsed_size_limits: Per-extension byte ceilings for caller-read formats.
            Other files retain the usual limits.
        js_test_configs: Whether to read the Vitest and Jest configs. A walk that does
            not use ``is_test`` passes False and saves the reads.
        records_dir: Where :meth:`describe` keeps its answers between runs
            (:mod:`.file_records`). Without it every file is read.
    """

    def __init__(
        self,
        repo_root: Path,
        *,
        max_file_size_kb: int = 500,
        extra_ignore_filename: str = REPOWISE_IGNORE_FILENAME,
        extra_exclude_patterns: list[str] | None = None,
        include_submodules: bool = False,
        include_nested_repos: bool = False,
        keep_unparsed: frozenset[str] = frozenset(),
        unparsed_size_limits: dict[str, int] | None = None,
        js_test_configs: bool = True,
        records_dir: Path | None = None,
    ) -> None:
        self.repo_root = repo_root.resolve()
        self._keep_unparsed = keep_unparsed
        self._unparsed_size_limits = unparsed_size_limits or {}
        self.max_file_size_bytes = max_file_size_kb * 1024
        self._extra_ignore_filename = extra_ignore_filename
        self._gitignore = load_gitignore_spec(self.repo_root)
        # Read once: the root file's lines feed both the spec and its re-includes.
        root_ignore_lines = repowise_ignore_lines(self.repo_root, extra_ignore_filename)
        self._extra_ignore = _compile_gitignore(root_ignore_lines)
        self._blocked_patterns = _BLOCKED_FILENAME_SPEC
        patterns = extra_exclude_patterns or []
        self._extra_exclude = _compile_gitignore(patterns)
        self._reincluded_patterns: tuple[re.Pattern[str], ...] = _compile_reincluded_patterns(
            (*root_ignore_lines, *patterns)
        )
        self._output_dir_cache: dict[Path, bool] = {}
        # Absolute dir path -> that directory's nested ignore spec. The root is
        # pre-seeded because its files are already loaded above.
        self._dir_ignore_cache: dict[str, _DirIgnore] = {
            str(self.repo_root): _DirIgnore(
                _compile_gitignore([]), self._extra_ignore, self._reincluded_patterns
            ),
        }
        # Lazy: read only once a .gitignore rule matches something.
        self._tracked: _TrackedPaths | None = None
        self._tracked_lock = threading.Lock()
        # Gitignored dirs walked only for the tracked files they hold. A nested
        # rule is matched against the child name alone, so without this the
        # untracked files beside a tracked `.gitkeep` would slip in.
        self._ignored_tracked_dirs: set[str] = set()
        # Per path component, so a deep tree judges each directory once.
        self._gitignore_level_cache: dict[tuple[str, bool], str | None] = {}
        self._gitignore_chain_cache: dict[tuple[str, ...], tuple[tuple[int, pathspec.PathSpec], ...]] = {}
        # Parsed even when submodules are included: the set exempts them from
        # the nested-repo skip, since an initialized submodule has a `.git` file.
        submodules = _parse_gitmodules(self.repo_root)
        self._submodule_paths: frozenset[str] = frozenset(submodules)
        self._include_submodules = include_submodules
        self._include_nested_repos = include_nested_repos
        # Lazy: collecting them walks the tree, and boundary-only callers
        # (:meth:`package_root_dirs`, :meth:`dir_chain_skipped`) never need them.
        self._console_scripts: ConsoleScriptTables | None = None
        self._console_scripts_prune_nested = not (include_submodules or include_nested_repos)
        self._js_test_configs = js_test_configs
        self._records_dir = records_dir
        self._records: FileRecords | None = None
        self.stats = TraversalStats()
        if not include_submodules:
            self.stats.unindexed_submodules = [
                {"path": path, "url": url} for path, url in sorted(submodules.items())
            ]
        self._count_lock = threading.Lock()
        self._console_scripts_lock = threading.Lock()
        self._dir_ignore_lock = threading.Lock()
        # Repo-relative dir -> whether it holds a package manifest; asked only
        # about test-helper-named dirs (see :meth:`_is_package_root_dir`).
        self._package_root_cache: dict[str, bool] = {}
        # Repo-relative POSIX dir -> whether it or an ancestor is pruned. Filled
        # by :meth:`_walk` and :meth:`dir_chain_skipped`, so the manifest and
        # package scans after the walk decide each directory once, not once per
        # level of every path below it.
        self._dir_skipped: dict[str, bool] = {}
        self._root_cut = len(str(self.repo_root).rstrip(os.sep)) + 1
        log.info(
            "FileTraverser initialised",
            repo_root=str(self.repo_root),
            max_file_size_kb=max_file_size_kb,
            extra_exclude_patterns=len(patterns),
            submodules_skipped=0 if include_submodules else len(self._submodule_paths),
            include_nested_repos=include_nested_repos,
        )

    # ------------------------------------------------------------------
    # Console scripts (lazy, see __init__)
    # ------------------------------------------------------------------

    def _console_script_tables(self) -> ConsoleScriptTables:
        """Dotted-module targets of pyproject console scripts, read once.

        A CLI entry module has no in-repo importer, so without this it reads as
        unreachable unless its filename matches an entry-stem heuristic.

        Double-checked locking, because the first callers are
        :meth:`_build_file_info` workers in the ingestion thread pool and each
        duplicate computation is a full repo walk. ``functools.cached_property``
        has no lock since 3.12, so it cannot stand in. Readers stay lock-free
        once the finished tuple is published.
        """
        if self._console_scripts is None:
            with self._console_scripts_lock:
                # A racer may have filled it while this thread waited.
                if self._console_scripts is None:
                    self._console_scripts = _collect_console_scripts(
                        self.repo_root,
                        prune_nested_git=self._console_scripts_prune_nested,
                        js_test_configs=self._js_test_configs,
                    )
        return self._console_scripts

    @property
    def pytest_roots(self) -> PytestRoots:
        """Where pytest collects, from the configs the console-script pass read."""
        return self._console_script_tables().pytest_roots

    @property
    def phpunit_roots(self) -> PhpunitRoots:
        """Where PHPUnit collects, from the configs the console-script pass read."""
        return self._console_script_tables().phpunit_roots

    @property
    def dotnet_test_projects(self) -> DotnetTestProjects:
        """The .NET test projects, from the .csproj files the config pass read."""
        return self._console_script_tables().dotnet_test_projects

    @property
    def _console_script_names(self) -> frozenset[str]:
        return self._console_script_tables().names

    @property
    def console_script_names(self) -> frozenset[str]:
        """Launcher names the repo's ``pyproject.toml`` files declare, read once per walk."""
        return self._console_script_tables().names

    @property
    def _console_script_modules(self) -> frozenset[str]:
        return self._console_script_tables().modules

    @property
    def _distributions(self) -> frozenset[str]:
        return self._console_script_tables().distributions

    @property
    def _distribution_inits(self) -> frozenset[str]:
        return self._console_script_tables().package_inits

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def traverse(self) -> Iterator[FileInfo]:
        """Yield FileInfo for every includable source file in the repo."""
        for abs_path in self._walk():
            info = self._describe_one(abs_path)
            if info is not None:
                with self._count_lock:
                    self.stats.included += 1
                    self.stats.lang_counts[info.language] = (
                        self.stats.lang_counts.get(info.language, 0) + 1
                    )
                yield info

    def describe(
        self,
        paths: Sequence[Path],
        *,
        on_done: Callable[[int], None] | None = None,
        on_error: Callable[[Path, Exception], None] | None = None,
    ) -> list[FileInfo | None]:
        """The FileInfo of each of *paths*, in their order; None for a file left out.

        *on_done* hears how many files were just done. *on_error* takes a file that
        could not be described, which then counts as left out; without it that raises.
        """

        # A record does not say which extra extensions its walk was told to keep.
        if self._records_dir is not None and not self._keep_unparsed:
            from .file_records import FileRecords

            self._records = FileRecords(
                self.repo_root,
                self._records_dir,
                configs=self._console_script_tables().digest,
                time_step=_TIME_STEP_SECONDS,
            )

        def one(path: Path) -> FileInfo | None:
            try:
                return self._describe_one(path)
            except Exception as exc:
                if on_error is None:
                    raise
                on_error(path, exc)
                return None

        infos = map_files(one, paths, on_done)
        if self._records is not None:
            self._records.save()
            self._records = None  # what git said holds for this walk only
        return infos

    def _describe_one(self, abs_path: Path) -> FileInfo | None:
        """:meth:`_build_file_info`, which reads the start of the file once."""
        _START.path, _START.read = abs_path, None
        try:
            return self._build_file_info(abs_path)
        finally:
            _START.path = _START.read = None

    def listing(self) -> int | None:
        """One number for every file the path rules keep, each with its times, size and id.

        It moves when a file is written, added or taken away. What a walk makes of a
        file follows from its place and its bytes, so two equal listings are two walks
        that take the same files. It costs a fraction of :meth:`traverse`. None when a
        file is there and tells nothing.
        """
        found = 0
        for abs_path in self._walk():
            try:
                stat = self._stat_inside(abs_path)
            except FileNotFoundError:
                continue
            except OSError:
                return None
            if stat is None:
                continue
            rel_str = str(abs_path)[self._root_cut :].replace(os.sep, "/")
            if self._excluding_rule(abs_path, rel_str) is None:
                found = _with_file(found, rel_str, stat)
        return found

    def get_repo_structure(self, files: list[FileInfo] | None = None) -> RepoStructure:
        """Analyse high-level repo structure including monorepo detection.

        Pass an already-traversed *files* list to avoid a redundant full
        traversal.  If omitted the repo is traversed from scratch.
        """
        if files is None:
            files = list(self.traverse())

        lang_counts: dict[str, int] = {}
        entry_points: list[str] = []
        application_mains: list[str] = []

        launchers = (
            self._android_launchers(files) | self._plugin_mains(files) | self._shell_launched(files)
        )
        for f in files:
            if f.path in launchers and not f.is_test:
                # Stamped on the file too, so the graph and the curated list,
                # which read the file, agree with this structure.
                f.is_application_main = f.is_entry_point = f.is_reachability_root = True
            lang_counts[f.language] = lang_counts.get(f.language, 0) + 1
            if f.is_entry_point:
                entry_points.append(f.path)
                if f.is_application_main:
                    application_mains.append(f.path)

        # Display-only estimate (~40 bytes/line), so no file is opened to count.
        total_loc = sum(f.size_bytes // 40 for f in files)

        total = max(sum(lang_counts.values()), 1)
        lang_dist = {k: round(v / total, 3) for k, v in sorted(lang_counts.items())}

        packages, is_monorepo = self._detect_monorepo()

        return RepoStructure(
            is_monorepo=is_monorepo,
            packages=packages,
            root_language_distribution=lang_dist,
            total_files=len(files),
            total_loc=total_loc,
            entry_points=sorted(entry_points),
            application_mains=sorted(application_mains),
        )

    def _android_launchers(self, files: list[FileInfo]) -> set[str]:
        """Launcher activity sources: an Android app has no main function, its
        manifest names the activity the launcher starts and the app begins there."""
        if not any(f.language in ("java", "kotlin") for f in files):
            return set()
        from .framework_edges.android_manifest import launcher_application_mains

        return launcher_application_mains(self.repo_root, [f.path for f in files if not f.is_test])

    def _plugin_mains(self, files: list[FileInfo]) -> set[str]:
        """Plugin classes a server starts: a Bukkit, Spigot or Paper plugin has no
        main function, its ``plugin.yml`` names the class the server constructs."""
        if not any(f.language in ("java", "kotlin") for f in files):
            return set()
        from .framework_edges.bukkit_plugin import plugin_application_mains

        return plugin_application_mains(self.repo_root, [f.path for f in files if not f.is_test])

    def _shell_launched(self, files: list[FileInfo]) -> set[str]:
        """Scripts a shallow shell launcher runs (``./manager.py``, ``python3 x.py``).

        A program started by a launcher script often has no conventional name;
        the launcher is the evidence. Only scripts at the root or one level
        down are read, the ones a reader runs.
        """
        if not any(f.language == "shell" for f in files):
            return set()
        from ..entry_candidacy import shell_launched_paths

        indexed = {f.path for f in files if not f.is_test}
        found: set[str] = set()
        for f in files:
            if f.language != "shell" or f.is_test:
                continue
            if entry_point_depth(f.path) > SHALLOW_ENTRY_DEPTH:
                continue
            head = _head(Path(f.abs_path), None, _APPLICATION_MAIN_SNIFF_BYTES)
            if head is not None:
                text = head.decode("utf-8", errors="ignore")
                found |= shell_launched_paths(f.path, text) & indexed
        return found

    # ------------------------------------------------------------------
    # Internal: walking
    # ------------------------------------------------------------------

    def _walk(self) -> Iterator[Path]:
        """Yield all absolute file paths, skipping blocked directories."""
        # The walk decides every directory it reaches; a verdict asked for
        # before it (``_ignored_tracked_dirs`` still empty) must not outlive it.
        self._dir_skipped.clear()
        for dirpath, dirnames, filenames in os.walk(self.repo_root, onerror=self._on_unlistable):
            # Readable but not searchable: it lists, yet every stat below it fails.
            # A POSIX mode; on Windows the call is slow and does not answer for a folder.
            if os.name == "posix" and not os.access(dirpath, os.X_OK):
                self._on_unlistable(PermissionError(errno.EACCES, "Permission denied", dirpath))
                dirnames.clear()
                continue
            dirpath_obj = Path(dirpath)
            rel_dir = dirpath_obj.relative_to(self.repo_root)

            # Load per-directory .repowiseIgnore for subdirectory pruning.
            dir_ignore = self._get_dir_ignore(dirpath_obj)

            # Prune ignored directories in-place (affects os.walk recursion)
            kept = []
            for d in dirnames:
                child = rel_dir / d
                skipped = self._should_skip_dir(d, child, dir_ignore)
                if _WALK_ENTERS_JUNCTIONS and not skipped:
                    skipped = link_leaves(dirpath_obj / d, self.repo_root)
                    if skipped and not (dirpath_obj / d).is_symlink():
                        self._note_outside_folder(dirpath_obj / d)
                self._dir_skipped[child.as_posix()] = skipped
                if not skipped:
                    kept.append(d)
            dirnames[:] = sorted(kept)

            for filename in sorted(filenames):
                self.stats.total_paths_walked += 1
                yield dirpath_obj / filename

    def _on_unlistable(self, exc: OSError) -> None:
        """Stop the walk at a folder it could not list, unless no indexed file is lost.

        Only folders the ignore rules kept get here. One that is gone has no
        files left to miss. One git tracks nothing in (a service's private data
        folder) is skipped with a warning; without git's word on it, the walk stops.
        """
        path = Path(exc.filename)
        is_root = path == self.repo_root
        if not is_root and isinstance(exc, FileNotFoundError | NotADirectoryError):
            return
        rel = str(path) if is_root else path.relative_to(self.repo_root).as_posix()
        # Git's listing does not look inside submodules or nested repositories.
        git_can_tell = not (is_root or self._include_submodules or self._include_nested_repos)
        if (
            git_can_tell
            and self._tracked_paths().files
            and not self._is_tracked(rel, is_dir=True)
        ):
            log.warning("Skipping unlistable untracked folder", path=rel, error=exc.strerror)
            if rel not in self.stats.unlistable_dirs:
                self.stats.unlistable_dirs.append(rel)
            return
        raise UnlistableDirectoryError(
            f"Cannot list the folder '{rel}' ({exc.strerror}), so its files would be read as "
            f"deleted. Restore access to it, or exclude it in {self._extra_ignore_filename}, "
            "and run again."
        ) from exc

    def _get_dir_ignore(self, dirpath: Path) -> _DirIgnore:
        """Return the per-directory ignore specs, loading and caching on first access.

        The directory's nested ``.gitignore`` and ``.repowiseIgnore``. The
        ``.gitignore`` applies to every path below the directory, as in git
        (see :meth:`_gitignore_excluded_by`); ``.repowiseIgnore`` patterns are
        matched against the immediate child name.

        Read outside the lock and written under it, like
        :meth:`_console_script_tables`, since the callers are per-path workers.
        """
        key = str(dirpath)
        spec = self._dir_ignore_cache.get(key)
        if spec is None:
            spec = _DirIgnore(
                load_extra_ignore_spec(dirpath, ".gitignore"),
                load_extra_ignore_spec(dirpath, self._extra_ignore_filename),
                _load_dir_reincluded_patterns(dirpath, self._extra_ignore_filename),
            )
            with self._dir_ignore_lock:
                # Keep the first published spec so every caller shares one object.
                spec = self._dir_ignore_cache.setdefault(key, spec)
        return spec

    def _tracked_paths(self) -> _TrackedPaths:
        """Git's tracked files under the root, read once; empty outside a repo.

        Double-checked locking as in :meth:`_console_script_tables`: the first
        caller may be a per-path worker, and each duplicate is a git call.
        """
        if self._tracked is None:
            with self._tracked_lock:
                if self._tracked is None:
                    # Deferred: git_refs reaches analysis modules that import ingestion.
                    from ..git_refs import tracked_paths

                    files = tracked_paths(str(self.repo_root))
                    dirs = {p.as_posix() for f in files for p in Path(f).parents}
                    dirs.discard(".")
                    self._tracked = _TrackedPaths(files, frozenset(dirs))
        return self._tracked

    def _is_tracked(self, rel_str: str, *, is_dir: bool = False) -> bool:
        """Whether git tracks the file, or for a directory any file under it.

        Git ignores only untracked paths, so a ``.gitignore`` match yields to
        this: a broad rule such as ``logs`` cannot drop a file a nested
        ``.gitignore`` re-included with ``!`` and git tracks.
        """
        tracked = self._tracked_paths()
        return rel_str in (tracked.dirs if is_dir else tracked.files)

    def _in_blocked_dir(self, rel_str: str, dir_ignore: _DirIgnore | None) -> bool:
        return in_blocked_dir(
            rel_str,
            self.repo_root,
            self._output_dir_cache,
            reincluded_patterns=self._reincluded_patterns,
            is_dir=True,
            dir_ignore=dir_ignore,
            extra_ignore_filename=self._extra_ignore_filename,
        )

    def _is_dir_ignored(self, dirname: str, rel_str: str, dir_ignore: _DirIgnore | None) -> bool:
        dir_slash = f"{dirname}/"
        if self._extra_ignore.match_file(f"{rel_str}/") or self._extra_exclude.match_file(
            f"{rel_str}/"
        ):
            return True
        if dir_ignore is not None and dir_ignore.extra.match_file(dir_slash):
            return True
        # A root rule that names the directory prunes it even if a nested ``!``
        # re-includes it, as before: git would list the files, the index keeps
        # them out (pinned by TestTrackedFilesNeverGitignored).
        by_level = self._gitignore_excluded_by(Path(rel_str), is_dir=True)
        excluded = by_level is not None or self._gitignore.match_file(rel_str + "/")
        return self._dir_gitignored(rel_str, excluded)

    def _gitignore_excluded_by(self, rel_path: Path, *, is_dir: bool = False) -> str | None:
        """Which ``.gitignore`` level excludes *rel_path*, as git decides it.

        ``"nested"`` or ``"root"`` for the level whose rule excluded the path
        or the first of its ancestor directories that is excluded; ``None``
        when git would not ignore it. Git applies a directory's ``.gitignore``
        to everything below it, each pattern relative to that directory, and
        the deepest file with a matching rule decides, so ``pkg/.gitignore``
        holding ``gen/`` reaches ``pkg/src/gen`` and a ``!`` rule nearer the
        path overrides one further up. Each path component is judged on its
        own, from the top: git never descends into an excluded directory, so
        a ``!`` rule that matches only a file cannot re-include it, and a
        ``!src/`` rule matches the directory, not the files below it.
        """
        parts = rel_path.parts
        for end in range(1, len(parts) + 1):
            as_dir = is_dir or end < len(parts)
            prefix = "/".join(parts[:end])
            key = (prefix, as_dir)
            if key not in self._gitignore_level_cache:
                self._gitignore_level_cache[key] = self._gitignore_level(parts, end, as_dir)
            if (level := self._gitignore_level_cache[key]) is not None:
                return level
        return None

    def _gitignore_level(self, parts: tuple[str, ...], end: int, as_dir: bool) -> str | None:
        """The level that excludes ``parts[:end]`` itself, deepest file first."""
        suffix = "/" if as_dir else ""
        for depth, spec in self._gitignore_chain(parts[: end - 1]):
            include = _own_gitignore_verdict(spec, "/".join(parts[depth:end]) + suffix)
            if include is not None:
                return "nested" if include else None
        include = _own_gitignore_verdict(self._gitignore, "/".join(parts[:end]) + suffix)
        return "root" if include else None

    def _gitignore_chain(self, parts: tuple[str, ...]) -> tuple[tuple[int, pathspec.PathSpec], ...]:
        """The nested ``.gitignore`` files with rules from *parts* up, deepest first, with their depth."""
        if not parts:
            return ()
        chain = self._gitignore_chain_cache.get(parts)
        if chain is None:
            chain = self._gitignore_chain(parts[:-1])
            spec = self._get_dir_ignore(self.repo_root.joinpath(*parts)).gitignore
            if spec.patterns:
                chain = ((len(parts), spec), *chain)
            self._gitignore_chain_cache[parts] = chain
        return chain

    def _should_skip_dir(
        self,
        dirname: str,
        rel_path: Path,
        dir_ignore: _DirIgnore | None = None,
    ) -> bool:
        rel_str = rel_path.as_posix()
        # Submodules and nested repos are hard boundaries; negation rules never bypass them.
        if self._is_repo_boundary(rel_str, self.repo_root / rel_path):
            return True
        if dirname in _BLOCKED_DIRS:
            return self._in_blocked_dir(rel_str, dir_ignore)
        if self._is_dir_ignored(dirname, rel_str, dir_ignore):
            return True
        if dirname in _OUTPUT_DIR_NAMES or dirname in UNITY_STATE_DIR_NAMES:
            return self._in_blocked_dir(rel_str, dir_ignore)
        return False

    def _dir_gitignored(self, rel_str: str, excluded: bool) -> bool:
        """Whether ``.gitignore`` prunes the directory, which it may not if git tracks a file in it."""
        if not (excluded or self._in_ignored_tracked_dir(rel_str)):
            return False
        if not self._is_tracked(rel_str, is_dir=True):
            return True
        self._ignored_tracked_dirs.add(rel_str)
        return False

    def _in_ignored_tracked_dir(self, rel_str: str) -> bool:
        """Whether a gitignored directory kept for its tracked files holds *rel_str*."""
        end = rel_str.rfind("/") if self._ignored_tracked_dirs else -1
        while end > 0:
            if rel_str[:end] in self._ignored_tracked_dirs:
                return True
            end = rel_str.rfind("/", 0, end)
        return False

    def _is_repo_boundary(self, rel_str: str, abs_path: Path) -> bool:
        """True (and counted) for an excluded submodule or a nested git repo."""
        is_submodule = rel_str in self._submodule_paths
        if is_submodule and not self._include_submodules:
            self.stats.skipped_submodule += 1
            return True
        # A nested git repo is an independent unit, as in the workspace scanner.
        # Included submodules carry a `.git` file too, so they are exempt.
        if self._include_nested_repos or is_submodule or not _is_nested_git_repo(abs_path):
            return False
        self.stats.skipped_nested_repo += 1
        if len(self.stats.nested_repo_paths) < _MAX_NESTED_REPO_PATHS:
            self.stats.nested_repo_paths.append(rel_str)
        else:
            self.stats.nested_repo_paths_truncated = True
        log.debug("Skipping nested git repo", path=rel_str)
        return True

    # ------------------------------------------------------------------
    # Internal: FileInfo construction
    # ------------------------------------------------------------------

    def _oversize_skip_reason(
        self, abs_path: Path, size_bytes: int, source: bytes | None = None
    ) -> _OversizeSkip | None:
        """This traverser's size verdict for one file. See :func:`size_verdict`."""
        limit = self.max_file_size_bytes
        if self._unparsed_size_limits:
            language = _language_from_name_or_ext(abs_path)
            if language is None or language in _SKIP_GENERATED_CHECK:
                limit = self._unparsed_size_limits.get(abs_path.suffix.lower(), limit)
        return size_verdict(abs_path, size_bytes, max_file_size_bytes=limit, source=source)

    def _record_skipped_source(
        self, records: list[SkippedSourceFile], cap: int, record: SkippedSourceFile
    ) -> bool:
        """Note a skipped file by name. Caller holds ``_count_lock``.

        Returns False once ``cap`` is reached, so each caller can raise its own
        truncation flag.
        """
        if len(records) >= cap:
            return False
        records.append(record)
        return True

    def _count(self, counter: str) -> None:
        """Increment the :class:`TraversalStats` field named *counter*."""
        with self._count_lock:
            setattr(self.stats, counter, getattr(self.stats, counter) + 1)

    def _skip_oversized(self, abs_path: Path, rel_str: str, size_bytes: int) -> bool:
        # The ceiling depends on the language, found by a lookup with no I/O,
        # so a large media file is still rejected on its stat alone.
        reason = self._oversize_skip_reason(abs_path, size_bytes)
        if reason is None:
            return False
        with self._count_lock:
            self.stats.skipped_oversized += 1
            records = (
                self.stats.skipped_source_files
                if reason.is_source
                else self.stats.oversized_unparsed_files
            )
            records.append(
                SkippedSourceFile(
                    rel_str,
                    size_bytes // 1024,
                    reason.reason if reason.is_source else "no_parser_over_max_size",
                )
            )
        log.debug(
            "Skipping oversized file",
            path=rel_str,
            size_kb=size_bytes // 1024,
            reason=reason.reason,
        )
        return True

    def _excluding_rule(self, abs_path: Path, rel_str: str) -> str | None:
        """The stats counter of the first path rule that excludes this file, if any."""
        if abs_path.suffix.lower() in _BLOCKED_EXTENSIONS:
            return "skipped_blocked_extension"
        level = self._gitignore_excluded_by(Path(rel_str))
        if self._root_gitignored(rel_str, level):
            return "skipped_gitignore"
        if self._extra_ignore.match_file(rel_str):
            return "skipped_extra_ignore"
        if self._extra_exclude.match_file(rel_str):
            return "skipped_extra_exclude"
        if self._dir_ignore_drops(abs_path, rel_str, level):
            return "skipped_dir_ignore"
        if self._blocked_patterns.match_file(rel_str):
            return "skipped_blocked_pattern"
        if is_repowise_output(abs_path, rel_str):
            return "skipped_repowise_output"
        return None

    def _root_gitignored(self, rel_str: str, level: str | None) -> bool:
        """Whether the root ``.gitignore`` (or a kept ignored dir) drops an untracked file."""
        ignored = level == "root" or self._in_ignored_tracked_dir(rel_str)
        return ignored and not self._is_tracked(rel_str)

    def _dir_ignore_drops(self, abs_path: Path, rel_str: str, level: str | None) -> bool:
        """Whether nested ignore files drop the file: the parent's ``.repowiseIgnore``
        by name, or a ``.gitignore`` in any directory above it."""
        dir_ignore = self._get_dir_ignore(abs_path.parent)
        if dir_ignore.extra.match_file(abs_path.name):
            return True
        return level == "nested" and not self._is_tracked(rel_str)

    def _resolve_language(
        self, abs_path: Path, rel_str: str, size_bytes: int
    ) -> LanguageTag | None:
        """The file's language, or None (counted) when it is binary or unparseable."""
        # Name/extension lookup does no I/O; only an unrecognised extension
        # pays for binary and shebang sniffing.
        language = _content_language(abs_path, _language_from_name_or_ext(abs_path))
        shebang_language = None
        if language in (None, "unknown"):
            binary = _is_binary(abs_path)
            if not binary:
                shebang_language = _detect_by_shebang(abs_path)
                if shebang_language != "unknown":
                    return shebang_language
            from .document_extractors import document_extractor_for_path

            if document_extractor_for_path(abs_path) is not None:
                return "markdown"
            if binary:
                self._count("skipped_binary")
                return None
        if language not in (None, "unknown"):
            return language
        language = shebang_language or _detect_by_shebang(abs_path)
        if language == "unknown" and abs_path.suffix.lower() not in self._keep_unparsed:
            self._note_unknown_language(abs_path, rel_str, size_bytes)
            return None
        return language

    def _note_unknown_language(self, abs_path: Path, rel_str: str, size_bytes: int) -> None:
        # A walk that keeps these formats still drops the generated ones.
        repo_read = abs_path.suffix.lower() in REPO_READ_EXTENSIONS and not _is_generated(abs_path)
        with self._count_lock:
            self.stats.skipped_unknown_language += 1
            if repo_read:
                self.stats.repo_read_files.append(rel_str)
            # Dead-code analysis reads these to see whether a symbol is named
            # in a file nothing parses. The graph is untouched either way.
            suffix = abs_path.suffix.lower()
            if suffix in _TEMPLATE_EXTENSIONS:
                self.stats.template_files.append(rel_str)
            elif suffix in CYTHON_EXTENSIONS:
                self.stats.cython_files.append(rel_str)
            elif suffix in _REFERENCE_BEARING_EXTENSIONS and (
                not self._record_skipped_source(
                    self.stats.unknown_language_files,
                    _MAX_UNKNOWN_LANGUAGE_PATHS,
                    SkippedSourceFile(rel_str, size_bytes // 1024, "unknown_language"),
                )
            ):
                self.stats.unknown_language_files_truncated = True

    def _skip_generated(self, abs_path: Path, rel_str: str, language: LanguageTag) -> bool:
        # An include fragment is exempt even when generated: it is pasted into a
        # hand-written unit, and dropping it loses the call sites it holds (#1600).
        if (
            language in _SKIP_GENERATED_CHECK
            or abs_path.suffix.lower() in INCLUDE_FRAGMENT_EXTENSIONS
            or not _is_generated(abs_path)
        ):
            return False
        with self._count_lock:
            self.stats.skipped_generated += 1
            self.stats.generated_files.append(rel_str)
        log.debug("Skipping generated file", path=rel_str)
        return True

    def _note_listed(self, rel_str: str, stat: os.stat_result) -> None:
        # Another write within the file system's time step would leave the same time.
        just_written = stat.st_mtime >= time.time() - _TIME_STEP_SECONDS
        with self._count_lock:
            if just_written:
                self.stats.listed = None
            elif self.stats.listed is not None:
                self.stats.listed = _with_file(self.stats.listed, rel_str, stat)

    def _admit(
        self, abs_path: Path
    ) -> tuple[str, os.stat_result, LanguageTag, tuple | None] | FileInfo | None:
        """The file's record from an earlier walk; else its repo-relative path, stat,
        language and record key; or None (counted) when left out."""
        _SNIFF.failed = False
        try:
            return self._judge(abs_path)
        finally:
            if _SNIFF.failed:  # locked for a moment: the next walk may read it
                with self._count_lock:
                    self.stats.listed = None

    def _stat_inside(self, abs_path: Path) -> os.stat_result | None:
        """The file's stat, or None for a link to a file outside the repository."""
        stat = abs_path.lstat()
        if not stat_mode.S_ISLNK(stat.st_mode):
            return stat
        target = abs_path.stat()
        return None if link_leaves(abs_path, self.repo_root) else target

    def _note_outside_link(self, rel_str: str) -> None:
        with self._count_lock:
            self.stats.skipped_outside_link += 1
            self.stats.outside_links.append(rel_str)

    def _note_outside_folder(self, folder: Path) -> None:
        """Note each file under a linked folder: an earlier index holds them one by one."""
        for dirpath, _dirs, filenames in walk_repo(folder):
            here = dirpath.relative_to(self.repo_root)
            for name in sorted(filenames):
                self._note_outside_link((here / name).as_posix())

    def _judge(
        self, abs_path: Path
    ) -> tuple[str, os.stat_result, LanguageTag, tuple | None] | FileInfo | None:
        try:
            stat = self._stat_inside(abs_path)
        except FileNotFoundError:
            return None
        except OSError:
            _SNIFF.failed = True
            return None
        # Every caller passes a path ``_walk`` joined onto the root, so slicing
        # the root off is ``relative_to`` without a Path per file.
        rel_str = str(abs_path)[self._root_cut :].replace(os.sep, "/")

        if stat is None:
            if (counter := self._excluding_rule(abs_path, rel_str)) is not None:
                self._count(counter)
            else:
                self._note_outside_link(rel_str)
            return None
        if self._skip_oversized(abs_path, rel_str, stat.st_size):
            if self._excluding_rule(abs_path, rel_str) is None:
                self._note_listed(rel_str, stat)
            return None
        if (counter := self._excluding_rule(abs_path, rel_str)) is not None:
            self._count(counter)
            return None
        self._note_listed(rel_str, stat)
        key = None
        if self._records is not None:
            key = self._records.key(rel_str, _language_from_name_or_ext(abs_path), stat)
            if key is not None and (known := self._records.find(key, abs_path, stat)) is not None:
                return known
        language = self._resolve_language(abs_path, rel_str, stat.st_size)
        if language is None or self._skip_generated(abs_path, rel_str, language):
            return None
        return rel_str, stat, language, key

    def _build_file_info(self, abs_path: Path) -> FileInfo | None:
        admitted = self._admit(abs_path)
        if admitted is None or isinstance(admitted, FileInfo):
            return admitted
        rel_str, stat, language, key = admitted
        _SNIFF.asked_folder = False
        size_bytes = stat.st_size
        extractor_name, extractor_version = _extractor_identity(abs_path, language)

        manifest_entry = (
            _is_console_script_target(rel_str, self._console_script_modules)
            or rel_str in self._distribution_inits
        )
        tables = self._console_script_tables()
        is_test = is_test_related_path(
            rel_str,
            language,
            roots=tables.pytest_roots,
            dotnet_projects=tables.dotnet_test_projects,
            phpunit_roots=tables.phpunit_roots,
            package_root=self._is_package_root_dir,
        ) or (
            # An Apex ``@IsTest`` class is test code whatever its name.
            rel_str.lower().endswith(CONTENT_TEST_SUFFIXES)
            and declares_test(rel_str, _read_head(abs_path))
        )
        if not is_test and tables.js_test_roots.by_dir:
            # Deferred: the analysis package imports ingestion.
            from ..analysis.test_case_text import collected_by_config

            is_test = collected_by_config(
                rel_str, tables.js_test_roots, lambda _path: _read_text(abs_path)
            )
        name_match = _name_is_entry(abs_path, language)
        named = name_match and not not_an_execution_start(rel_str, language)
        source, whole = _start_source(
            abs_path, language, size_bytes, whole_python=named or manifest_entry
        )
        boots = source is not None and boots_application(language, source)
        # A test-scoped ``@SpringBootApplication`` boots a test context, not the system.
        app_main = not is_test and boots
        start = _program_start(
            abs_path, rel_str, language, source, whole=whole, named=named or manifest_entry
        )
        # The source has the last word over a name: a ``server.go`` in a library
        # package or a ``lib.rs`` is no execution start, a ``cmd/x/x.go`` with
        # ``func main()`` is. A manifest entry stands unless the module is empty.
        # Either way a named file stays a reachability root, as a library's
        # ``lib.rs`` is reached by its users, not through the import graph.
        entry = (
            (named and start is not False)
            or start is True
            or (manifest_entry and not (start is False and _empty_module(source)))
            or app_main
        )
        # A header named like an entry (``app.h``) is no start, but it was a
        # root before headers were ruled out, and dead code keeps reading it so.
        root = entry or named or manifest_entry or (name_match and is_header(rel_str))
        info = FileInfo(
            path=rel_str,
            abs_path=str(abs_path),
            language=language,
            size_bytes=size_bytes,
            git_hash="",
            last_modified=datetime.fromtimestamp(stat.st_mtime),
            is_test=is_test,
            is_config=_is_config_file(language),
            is_api_contract=not is_test and _is_api_contract(abs_path, language),
            # A runner loads a test file, but no reader enters the system there.
            is_entry_point=entry and not is_test,
            is_manifest_entry=manifest_entry,
            is_reachability_root=root,
            is_application_main=app_main,
            extractor_name=extractor_name,
            extractor_version=extractor_version,
        )
        if key is not None and not (_SNIFF.failed or _SNIFF.asked_folder):
            self._records.keep(key, info, stat)
        return info

    def document_source_eligible(self, path: str, source: bytes) -> bool:
        """Apply current traversal policy to supplied document bytes, even after deletion."""
        relative = Path(path)
        if relative.is_absolute() or ".." in relative.parts:
            return False
        abs_path = self.repo_root / relative
        if self.dir_chain_skipped(relative.parent):
            return False
        if self._excluding_rule(abs_path, relative.as_posix()) is not None:
            return False
        return self._oversize_skip_reason(abs_path, len(source), source) is None

    def _is_package_root_dir(self, rel_dir: str) -> bool:
        """Whether *rel_dir* holds a package manifest, so it ships as a package.

        :mod:`..test_paths` asks this only about a ``test-utils/``-style
        directory, so it is a few stats per such directory rather than the full
        :meth:`package_manifests` scan. Racing workers compute the same answer,
        so the cache needs no lock.
        """
        _SNIFF.asked_folder = True
        cached = self._package_root_cache.get(rel_dir)
        if cached is None:
            base = self.repo_root / rel_dir
            # Manifests other than Cargo.toml always count as package roots.
            # An unpublished Cargo.toml does not, but another manifest in the
            # same directory still ships.
            has_other = any(
                (base / name).is_file() for name in _MANIFEST_FILES if name != "Cargo.toml"
            )
            has_cargo = (base / "Cargo.toml").is_file()
            cached = has_other or (has_cargo and _cargo_is_published(base / "Cargo.toml"))
            self._package_root_cache[rel_dir] = cached
        return cached

    # ------------------------------------------------------------------
    # Internal: monorepo detection
    # ------------------------------------------------------------------

    def _detect_monorepo(self) -> tuple[list[PackageInfo], bool]:
        """Packages: manifest directories at any depth, checked against workspaces.

        Candidates come from :meth:`package_root_dirs`, so a package the walk
        skips is neither reported nor scanned. Roots under test or example trees
        are dropped: a fixture or sample carries a manifest without being one
        of the repo's packages.

        A root workspace declaration (pnpm/npm/yarn, Cargo, uv, go.work) is the
        authority for its manifest kind: its members are ``declared``, and an
        undeclared root is dropped when one of its manifests is a declared kind
        (the package manager does not build it) or when it sits inside a
        declared member (a template or fixture shipped with that package).
        Undeclared roots of kinds no declaration covers are kept.
        """
        from ..support_paths import is_test_or_example_path
        from .workspace_members import declared_workspace_members, manifest_package_name

        packages: list[PackageInfo] = []
        members = declared_workspace_members(self.repo_root)
        all_members = set().union(*members.values())
        # Mirrors GraphBuilder._prune_nested_git.
        prune_nested = not (self._include_submodules or self._include_nested_repos)

        for rel_pkg, found in sorted(self.package_manifests().items()):
            pkg_dir = self.repo_root / rel_pkg
            manifests = sorted(found & _MANIFEST_FILES)
            if not manifests or is_test_or_example_path(f"{rel_pkg}/{manifests[0]}"):
                continue
            declaring = [m for m in manifests if rel_pkg in members.get(m, ())]
            if not declaring and (
                any(m in members for m in manifests)
                or any(p.as_posix() in all_members for p in Path(rel_pkg).parents)
            ):
                continue
            manifest = (declaring or manifests)[0]
            lang, entry_pts = _scan_package_dir(
                pkg_dir,
                self.repo_root,
                prune_nested_git=prune_nested,
                is_pruned=self.dir_chain_skipped,
            )
            packages.append(
                PackageInfo(
                    name=manifest_package_name(pkg_dir / manifest) or pkg_dir.name,
                    path=rel_pkg,
                    language=lang,
                    entry_points=entry_pts,
                    manifest_file=manifest,
                    declared=bool(declaring),
                )
            )

        return packages, len(packages) > 1

    def package_root_dirs(self) -> set[str]:
        """Every directory holding a package manifest, at any depth.

        Shares :func:`.package_roots.scan_package_roots` with health's module
        attribution, and this traverser's own skip semantics (nested-repo
        opt-ins included), so the two agree on what a package is.
        """
        return set(self.package_manifests())

    def package_manifests(self) -> dict[str, frozenset[str]]:
        """:meth:`package_root_dirs` with the manifest filenames each one holds."""
        from .package_roots import scan_package_manifests

        return scan_package_manifests(
            self.repo_root,
            is_pruned=self.dir_chain_skipped,
            prune_nested_git=not (self._include_submodules or self._include_nested_repos),
        )

    def dir_chain_skipped(self, rel_dir: Path) -> bool:
        """True if *rel_dir* (or any ancestor) would be pruned by ``_walk``.

        Reuses :meth:`_should_skip_dir` level by level, including each level's
        nested ignore spec, so monorepo package detection has exactly the same
        boundary semantics as file traversal.
        """
        if not rel_dir.parts:
            return False
        key = rel_dir.as_posix()
        skipped = self._dir_skipped.get(key)
        if skipped is None:
            parent = rel_dir.parent
            skipped = self.dir_chain_skipped(parent) or self._should_skip_dir(
                rel_dir.name, rel_dir, self._get_dir_ignore(self.repo_root / parent)
            )
            self._dir_skipped[key] = skipped
        return skipped

    def kept_files(self, rel_dir: str, names: list[str]) -> list[str]:
        """*names* in the POSIX *rel_dir*, less the untracked ones when it is a
        gitignored directory :meth:`dir_chain_skipped` kept only for the files
        git tracks in it. Ask after :meth:`dir_chain_skipped` decided *rel_dir*.
        """
        prefix = f"{rel_dir}/"
        if not rel_dir or not self._in_ignored_tracked_dir(f"{prefix}_"):
            return names
        return [name for name in names if self._is_tracked(prefix + name)]


# ---------------------------------------------------------------------------
# Module-level helpers
# ---------------------------------------------------------------------------


def _language_from_name_or_ext(abs_path: Path) -> LanguageTag | None:
    """Return language from filename or extension alone, with no file I/O.

    Returns None when the extension is not recognised, signalling that the
    caller should fall back to binary detection and shebang sniffing.
    """
    filename = abs_path.name
    if filename in SPECIAL_FILENAMES:
        return SPECIAL_FILENAMES[filename]
    language = _language_from_name_suffix(filename) or EXTENSION_TO_LANGUAGE.get(
        abs_path.suffix.lower()
    )
    # Aura markup suffixes are generic (`.app`, `.tokens`), so they route by
    # their bundle directory rather than by a repository-wide extension claim.
    if language is None and is_aura_markup_path(abs_path.as_posix()):
        return "aura"
    # ``.flow`` is also Flow's ``.js.flow``: a legacy Salesforce flow routes by its directory.
    if language is None and is_legacy_flow_path(abs_path.as_posix()):
        return "salesforce_flow"
    return language


def _extractor_identity(abs_path: Path, language: LanguageTag) -> tuple[str | None, str | None]:
    """The claiming document extractor's ``(name, version)``, or ``(None, None)``."""
    if language != "markdown" or _language_from_name_or_ext(abs_path) is not None:
        return None, None
    from .document_extractors import document_extractor_for_path

    claim = document_extractor_for_path(abs_path)
    if claim is None:
        return None, None
    name, extractor = claim
    return name, extractor.version


def _language_from_name_suffix(filename: str) -> LanguageTag | None:
    """The language a multi-dot name ending (``.flow-meta.xml``) claims, if any."""
    lowered = filename.lower()
    for suffix, tag in NAME_SUFFIX_TO_LANGUAGE.items():
        if lowered.endswith(suffix):
            return tag
    return None


# A declaration or an import that opens its own line, matched after comments
# are blanked because ``@interface`` is also a Doxygen command. ``#import``
# covers umbrella headers, which declare nothing themselves.
_OBJC_HEADER_DECLARATION_RE = re.compile(
    rb"^[ \t]*(?:@(?:interface|implementation|protocol)\b|#[ \t]*import\b)", re.MULTILINE
)

# Comment spans to blank before that match runs, so a commented-out or
# documented declaration cannot decide the routing.
_C_COMMENT_RE = re.compile(rb"//[^\n]*|/\*.*?(?:\*/|\Z)", re.DOTALL)

# Generous, because the first declaration can sit below a licence banner and
# per-method doc blocks.
_OBJC_HEADER_SNIFF_BYTES = 16384


class _Start(threading.local):
    """The start of the file this thread describes, once something asked for it."""

    path: Path | None = None
    read: bytes | None = None


_START = _Start()
#: Enough for every check of an ordinary file.
_START_BYTES = 16384


def _file_start(abs_path: Path, size: int) -> bytes:
    """The first *size* bytes of the file, read once while the walk describes it."""
    if _START.path is not abs_path:
        with open(abs_path, "rb") as f:
            return f.read(size)
    start = _START.read
    # Shorter than asked for: that was the whole file.
    if start is None or len(start) >= _START_BYTES < size:
        with open(abs_path, "rb") as f:
            start = f.read(max(size, _START_BYTES))
        _START.read = start[:_START_BYTES]
    return start[:size]


def _head(abs_path: Path, source: bytes | None, size: int) -> bytes | None:
    """The first *size* bytes of *source* when given, else of the file; ``None`` if unreadable."""
    if source is not None:
        return source[:size]
    try:
        return _file_start(abs_path, size)
    except OSError:
        _SNIFF.failed = True
        return None


def _objc_header_language(abs_path: Path, source: bytes | None = None) -> LanguageTag | None:
    """``objectivec`` for a ``.h`` that reads as Objective-C, else ``None``.

    One extension maps to one language for the whole repository, and ``.h``
    belongs to C++; claiming it for Objective-C as well would reroute every C
    and C++ header everywhere. Content is the only signal that can tell one
    ``.h`` from another: an ``@interface``, ``@implementation``, ``@protocol``
    or ``#import`` opening a line outside a comment is not C or C++.

    Called only where the extension lookup already answered ``cpp``, so it
    costs one read per ``.h`` file and nothing for anything else.
    """
    if abs_path.suffix.lower() != ".h":
        return None
    head = _head(abs_path, source, _OBJC_HEADER_SNIFF_BYTES)
    if head is None:
        return None
    # Blank the comments in place so line starts are preserved.
    head = _C_COMMENT_RE.sub(lambda m: b" " * len(m.group(0)), head)
    return "objectivec" if _OBJC_HEADER_DECLARATION_RE.search(head) else None


# Unlike .inl/.ipp/.tpp, .inc is shared with PL/I, Pascal and PHP. Keep the
# extension's C++ default only when the head contains a C/C++ construct.
_CPP_INC_SNIFF_BYTES = 16384
_CPP_INC_SIGNAL_RE = re.compile(
    rb"^[ \t]*#[ \t]*(?:include|define|undef|if|ifdef|ifndef|elif|else|endif|pragma|error|line)\b"
    rb"|\bnamespace\s+[A-Za-z_]|\btemplate\s*<"
    rb"|\b[A-Za-z_]\w*::[A-Za-z_]"
    rb"|\b(?:class|struct|union|enum)\s+[A-Za-z_]"
    rb"|\b(?:void|bool|char|short|int|long|float|double|auto)(?:\s+|\s*[*&]+\s*)[A-Za-z_]",
    re.MULTILINE,
)
_C_COMMENT_OR_STRING_RE = re.compile(
    rb"//[^\n]*|/\*.*?(?:\*/|\Z)|\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'",
    re.DOTALL,
)


def _inc_declarations(head: bytes) -> bytes:
    """Blank nested brace blocks and Pascal comments, retaining declarations.

    A brace alone cannot distinguish C++ code from a Pascal comment. C++
    declarations outside a body still supply evidence; text inside Pascal
    comments must not supply it, even when comments nest.
    """
    blanked = bytearray(head)
    closers: list[bytes] = []
    start = 0
    for m in re.finditer(rb"\{|\}|\(\*|\*\)", head):
        token = m.group()
        if token in (b"{", b"(*"):
            if not closers:
                start = m.start()
            closers.append(b"}" if token == b"{" else b"*)")
        elif closers and token == closers[-1]:
            closers.pop()
            if not closers:
                blanked[start : m.end()] = re.sub(rb"[^\n]", b" ", head[start : m.end()])
    if closers:
        blanked[start:] = re.sub(rb"[^\n]", b" ", head[start:])
    return bytes(blanked)


def _cpp_inc_language(abs_path: Path, source: bytes | None = None) -> LanguageTag | None:
    """``cpp`` for an .inc with C++ evidence outside comments and strings, else None.

    Includes in an unsupported language must stay unindexed, rather than
    becoming C++ files whose missing importers look like dead code.
    """
    head = _head(abs_path, source, _CPP_INC_SNIFF_BYTES)
    if head is None:
        return None
    head = _C_COMMENT_OR_STRING_RE.sub(lambda m: re.sub(rb"[^\n]", b" ", m.group(0)), head)
    if b"<?" in head:
        return None  # PHP's opening tags override any C++-like declarations.
    return "cpp" if _CPP_INC_SIGNAL_RE.search(_inc_declarations(head)) else None


# An XML declaration, a doctype or a ``<TS`` root element opening the file.
# No TypeScript file starts with one: a ``/// <reference>`` directive opens
# with a comment, and a generic never opens a file.
_QT_LINGUIST_HEAD_RE = re.compile(rb"\A(?:\xef\xbb\xbf)?\s*(?:<\?xml|<!DOCTYPE|<TS[\s>])")

# Enough for the declaration, the doctype and the root element.
_TS_SNIFF_BYTES = 512


def _typescript_language(abs_path: Path, source: bytes | None = None) -> LanguageTag | None:
    """``typescript``, or ``None`` for a ``.ts`` file that is a Qt Linguist translation.

    Qt keeps its translations in ``.ts`` files: XML with a ``<TS>`` root.
    Parsed as TypeScript, each one is a source file nothing imports, and so
    reads as unreachable code. It stays unindexed like any other XML file.
    Only the first few hundred bytes of a ``.ts`` file are read.
    """
    if abs_path.suffix.lower() != ".ts":
        return "typescript"
    head = _head(abs_path, source, _TS_SNIFF_BYTES)
    if head is not None and _QT_LINGUIST_HEAD_RE.match(head):
        return None
    return "typescript"


# DTrace scripts and USDT provider definitions share ``.d`` with the D language.
# Any one of these in the head marks DTrace: a ``dtrace`` shebang, a
# ``#pragma D`` option, a ``provider name {`` block, or a probe description
# (``provider:module:function:name``) opening a clause. None is valid D.
_DTRACE_HEAD_RE = re.compile(
    rb"\A#!.*\bdtrace\b"
    rb"|^[ \t]*#pragma[ \t]+D\b"
    rb"|^[ \t]*provider[ \t]+\w+[ \t]*\{"
    rb"|^[ \t]*[\w*?\-$.]*:[\w*?\-$.]*:[\w*?\-$.]*:[\w*?\-$.]+[ \t]*(?:[/{,]|\r?$)",
    re.MULTILINE,
)

_DTRACE_SNIFF_BYTES = 4096


def _dtrace_language(abs_path: Path, source: bytes | None = None) -> LanguageTag | None:
    """``dlang``, or ``None`` for a ``.d`` file that is a DTrace script or provider.

    Only the first few KB of a ``.d`` file are read.
    """
    if abs_path.suffix.lower() != ".d":
        return "dlang"
    head = _head(abs_path, source, _DTRACE_SNIFF_BYTES)
    if head is not None and _DTRACE_HEAD_RE.search(head):
        return None
    return "dlang"


# DCLGEN writes the table declaration, then the ``01`` record, at the top of a
# member; a 750-column table (the DB2 maximum) declares in about 62 KB.
_DCLGEN_SNIFF_BYTES = 131072


def _dclgen_language(abs_path: Path, source: bytes | None = None) -> LanguageTag | None:
    """``cobol`` for a ``.dcl`` DCLGEN member written for COBOL, else ``None``.

    ``.dcl`` is also PL/I DCLGEN output and OpenVMS DCL, so the extension
    alone claims nothing.
    """
    if abs_path.suffix.lower() != ".dcl":
        return None
    head = _head(abs_path, source, _DCLGEN_SNIFF_BYTES)
    return "cobol" if head is not None and is_cobol_dclgen(head) else None


# tcltest's suite files are ``*.test``, an extension other test tools share
# (LLVM lit), so a file is Tcl only when it loads tcltest.
_TCLTEST_REQUIRE = re.compile(
    rb'\bpackage[ \t]+require[ \t]+(?:-exact[ \t]+)?(?:tcltest|"tcltest"|\{tcltest\})(?=[\s;]|$)'
)


def _tcltest_language(abs_path: Path, source: bytes | None = None) -> LanguageTag | None:
    """``tcl`` for a ``.test`` file written for tcltest, else ``None``."""
    if abs_path.suffix.lower() != ".test":
        return None
    head = _head(abs_path, source, 8192)
    return "tcl" if head is not None and (b"::tcltest::" in head or _TCLTEST_REQUIRE.search(head)) else None


def _content_language(
    abs_path: Path, language: LanguageTag | None, source: bytes | None = None
) -> LanguageTag | None:
    """*language* from the name, or what content says for a shared extension.

    *source* is the file's bytes when the caller already holds them (a blob),
    so the working tree is not read in their place.
    """
    if language == "cpp":
        if abs_path.suffix.lower() == ".inc":
            return _cpp_inc_language(abs_path, source)
        return _objc_header_language(abs_path, source) or language
    if language == "typescript":
        return _typescript_language(abs_path, source)
    if language == "dlang":
        return _dtrace_language(abs_path, source)
    return language or _dclgen_language(abs_path, source) or _tcltest_language(abs_path, source)


def _detect_language(abs_path: Path, source: bytes | None = None) -> LanguageTag:
    """Detect the language of a file from name, extension, content, or shebang."""
    lang = _content_language(abs_path, _language_from_name_or_ext(abs_path), source)
    return lang if lang is not None else _detect_by_shebang(abs_path, source)


def _detect_by_shebang(abs_path: Path, source: bytes | None = None) -> LanguageTag:
    """Classify an interpreter line from the bytes supplied by the caller.

    A file with a document or config suffix is never sniffed: a ``.txt`` or
    ``.cfg`` file that starts with ``#!`` is data that holds a script (a
    template backup, a fixture), never a script itself.
    """
    if is_doc_or_config_path(abs_path.name):
        return "unknown"
    head = _head(abs_path, source, 800)
    if head is None:
        return "unknown"
    text = head.decode("utf-8", errors="ignore")
    first_line = text.splitlines()[0][:200] if text else ""
    if not first_line.startswith("#!"):
        return "unknown"
    for spec in _LANG_REGISTRY.all_specs():
        if any(token in first_line for token in spec.shebang_tokens):
            return spec.tag  # type: ignore[return-value]
    return "unknown"


def _is_binary(abs_path: Path) -> bool:
    """Return True if the file contains null bytes in the first 8 KB."""
    try:
        return b"\x00" in _file_start(abs_path, 8192)
    except OSError:
        _SNIFF.failed = True
        return True


def size_verdict(
    abs_path: Path,
    size_bytes: int,
    *,
    max_file_size_bytes: int = _DEFAULT_MAX_FILE_SIZE_BYTES,
    source: bytes | None = None,
) -> _OversizeSkip | None:
    """Whether this file is excluded on size, and why. None means "index it".

    Which ceiling applies depends on whether anything can actually read the
    file. A parserless file (lockfile, changelog, image, video) is bounded by
    *max_file_size_bytes*, the caller-facing knob, unless it resolves to a
    document an extractor claims and that extractor declares its own ceiling
    (*source*, when given, is the bytes to sniff instead of the file on disk;
    see :func:`~.document_extractors.document_source_ceiling`). A file whose language has a
    parser is bounded by :data:`_SOURCE_MAX_FILE_SIZE_BYTES`, which is
    deliberately *not* configurable: it is a memory budget (~95 MB of peak RSS
    per MB of source, times an 8-worker parse pool), not a preference, so
    raising the knob must not be able to lift it.

    Shared with the MCP layer so that "why is this file missing" is answered by
    the same code that made it missing.
    """
    language = _language_from_name_or_ext(abs_path)
    if language is None:
        # A document extractor's claim may declare its own source ceiling.
        from .document_extractors import document_source_ceiling

        max_file_size_bytes = document_source_ceiling(abs_path, max_file_size_bytes, source=source)
    # No parser, so size is the only signal.
    if language is None or language in _SKIP_GENERATED_CHECK:
        if size_bytes > max_file_size_bytes:
            return _OversizeSkip("over_max_size", is_source=False)
        return None
    if size_bytes > _SOURCE_MAX_FILE_SIZE_BYTES:
        return _OversizeSkip("over_max_size", is_source=True)
    # Only files the old cap would have dropped are worth the sample read;
    # below it a minified bundle is small enough to be harmless.
    if size_bytes > max_file_size_bytes:
        minified = _looks_minified(abs_path)
        if minified is None:
            return _OversizeSkip("unreadable", is_source=True)
        if minified:
            return _OversizeSkip("minified", is_source=True)
    return None


def _looks_minified(abs_path: Path) -> bool | None:
    """Return True if the file's mean line length says it is machine-packed.

    Reads only the head: a minified file's defining property is that it has
    almost no newlines, so the sample is representative by construction.

    Returns ``None`` when the file could not be read. The file still has to be
    skipped, but reporting an unreadable file as "looks minified" would send
    the user to check a bundler when the real problem is permissions.
    """
    try:
        with open(abs_path, "rb") as f:
            sample = f.read(_MINIFIED_SAMPLE_BYTES)
    except OSError:
        _SNIFF.failed = True
        return None
    if not sample:
        return False
    # +1 so a single-line file measures its own full length.
    return len(sample) / (sample.count(b"\n") + 1) > _MINIFIED_MEAN_LINE_BYTES


def walk_order(path: str) -> list[tuple[int, str]]:
    """Sort key giving repo-relative *path* its place in :meth:`FileTraverser.traverse`:
    a directory's files by name, then its subdirectories by name."""
    *dirs, name = path.split("/")
    return [*((1, d) for d in dirs), (0, name)]


def _is_generated(abs_path: Path) -> bool:
    """Return True if the file appears to be auto-generated.

    A generated-file banner sits on the first line or two, in a comment or a
    module docstring. Code and prose that merely mention codegen (a string
    literal "Auto-generated by …", a docstring about "the auto-generated
    client") are not banners; :func:`repowise.core.code_origin.is_generated_header`
    holds the rule.
    """
    name = abs_path.name
    if any(name.endswith(sfx) for sfx in _GENERATED_SUFFIXES):
        return True
    try:
        start = _file_start(abs_path, _START_BYTES)
        text = start.decode("utf-8", errors="ignore")
        header = text.replace("\r\n", "\n").replace("\r", "\n")[:512]
        if len(header) < 512 and len(start) == _START_BYTES:  # hardly any of it is UTF-8
            with open(abs_path, encoding="utf-8", errors="ignore") as f:
                header = f.read(512)
    except OSError:
        _SNIFF.failed = True
        return False
    return is_generated_header(header)


def _read_head(abs_path: Path) -> bytes:
    """The first 4 KB of a file, which is what a content rule reads; empty if unreadable."""
    try:
        return _file_start(abs_path, 4096)
    except OSError:
        _SNIFF.failed = True
        return b""


def _is_config_file(language: LanguageTag) -> bool:
    return language in ("yaml", "toml", "json", "dockerfile", "makefile")


# A spec named in its filename is a data file; ``openapi.ts`` is code that reads
# one, and a code file earns the flag only from its routes (api_contract_detector).
_API_SPEC_LANGUAGES: frozenset[str] = frozenset({"yaml", "json"})
_API_SPEC_NAME_WORDS: frozenset[str] = frozenset({"openapi", "swagger"})
# The version key every OpenAPI/Swagger document carries (``openapi: 3.1.0``,
# ``"swagger": "2.0"``); generator configs named after the format lack it.
_API_SPEC_VERSION_KEY = re.compile(
    rb"""^[^\S\n]*(?:\{\s*)?["']?(?:openapi|swagger)["']?\s*:\s*["']?\d""", re.M
)


def _is_api_contract(abs_path: Path, language: LanguageTag) -> bool:
    if language in ("proto", "graphql"):
        return True
    if language not in _API_SPEC_LANGUAGES:
        return False
    stem = abs_path.name.lower().rsplit(".", 1)[0]
    # Whole words only: ``tsconfig.api.json`` is not an API spec, ``api.yaml`` may be.
    if stem != "api" and _API_SPEC_NAME_WORDS.isdisjoint(re.split(r"[-_.]+", stem)):
        return False
    try:
        return _API_SPEC_VERSION_KEY.search(abs_path.read_bytes()) is not None
    except OSError:
        _SNIFF.failed = True
        return False


def _stem_is_entry_point(abs_path: Path, language: str) -> bool:
    return abs_path.stem.lower() in _entry_point_stems(language)


def _name_is_entry(abs_path: Path, language: str) -> bool:
    """Whether the file's *name* reads as an entry point.

    A guess: ``_build_file_info`` passes it through ``not_an_execution_start``,
    the correction the wiki's orientation list uses, and lets the source
    (``declared_program_start``) overrule it. A manifest-named file (a
    ``[project.scripts]`` target) is evidence, ORed in outside that gate.
    """
    filename = abs_path.name
    return (
        filename in _ENTRY_POINT_NAMES
        or filename.endswith(_ENTRY_POINT_NAME_SUFFIXES)
        or _stem_is_entry_point(abs_path, language)
    )


# Ceiling: a bootstrap call or Java ``main`` past the first 16 KB is missed (and
# then a longer file is left to its name, never contradicted). An application
# main is a short file; reading every JVM file whole would double the walk's I/O.
_APPLICATION_MAIN_SNIFF_BYTES = 16384
# A Python module a name or manifest proposed is read whole, up to this, to
# check it is not declaration-only; a longer one is left to its name.
_PYTHON_START_READ_BYTES = 1024 * 1024


def _read_text(abs_path: Path) -> str | None:
    try:
        return abs_path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        _SNIFF.failed = True
        return None


def _start_source(
    abs_path: Path, language: str, size_bytes: int, *, whole_python: bool
) -> tuple[str | None, bool]:
    """The source :func:`_program_start` and the Spring Boot check read, and
    whether it is the whole file. ``(None, False)`` for other languages.

    Any other Python module is read only for its ``__main__`` guard, which
    closes the module: its last 16 KB, so the walk does not read every Python
    file whole. Ceiling: a guard followed by more than that is missed.
    """
    if language not in APPLICATION_MAIN_LANGUAGES | PROGRAM_START_SOURCE_LANGUAGES:
        return None, False
    if language == "python" and not whole_python and size_bytes > _APPLICATION_MAIN_SNIFF_BYTES:
        tail = _tail(abs_path, _APPLICATION_MAIN_SNIFF_BYTES)
        return (None if tail is None else tail.decode("utf-8", errors="ignore")), False
    limit = _PYTHON_START_READ_BYTES if language == "python" else _APPLICATION_MAIN_SNIFF_BYTES
    head = _head(abs_path, None, limit)
    if head is None:
        return None, False
    return head.decode("utf-8", errors="ignore"), size_bytes <= limit and len(head) == size_bytes


def _tail(abs_path: Path, size: int) -> bytes | None:
    """The last *size* bytes of the file; ``None`` if unreadable."""
    try:
        with open(abs_path, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - size))
            return f.read(size)
    except OSError:
        _SNIFF.failed = True
        return None


def _program_start(
    abs_path: Path, rel_str: str, language: str, source: str | None, *, whole: bool, named: bool
) -> bool | None:
    """:func:`declared_program_start` for the file, reading a Go ``package main``
    whole when its head has no ``func main()``: only a program's own files pay."""
    start = declared_program_start(language, rel_str, source, whole=whole, named=named)
    if start is None and language == "go" and source is not None and not whole:
        try:
            text = abs_path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            _SNIFF.failed = True
            return None
        start = declared_program_start(language, rel_str, text, whole=True, named=named)
    return start


def _empty_module(source: str | None) -> bool:
    """Whether *source* holds no statement at all, a docstring and comments aside."""
    if source is None:
        return False
    import ast

    from ..pyparse import parse_python

    try:
        body = parse_python(source).body
    except (SyntaxError, ValueError):
        return False
    return all(isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant) for n in body)


class ConsoleScriptTables(NamedTuple):
    """What one pass over the repo's Python and .NET project configs yields."""

    names: frozenset[str]
    """Launcher names an installer drops in the environment's script dir."""
    modules: frozenset[str]
    """Dotted module targets, used for entry-point detection."""
    distributions: frozenset[str]
    """``[project].name`` values — the distributions this repo installs as."""
    package_inits: frozenset[str]
    """Repo-relative ``__init__.py`` of each distribution's own import package."""
    pytest_roots: PytestRoots = PytestRoots()
    """Where a bare pytest run collects tests, which decides a test-named module."""
    phpunit_roots: PhpunitRoots = PhpunitRoots()
    """Where PHPUnit collects tests, which decides a test-named PHP class."""
    dotnet_test_projects: DotnetTestProjects = DotnetTestProjects()
    """.NET test projects, which govern .cs files beneath them."""
    js_test_roots: JsTestRoots = JsTestRoots()
    """Where Vitest or Jest collects tests, whatever the files are named."""
    digest: str = ""
    """Of every config answer a file's record rests on (:mod:`.file_records`)."""


def _collect_console_scripts(
    repo_root: Path, *, prune_nested_git: bool = True, js_test_configs: bool = True
) -> ConsoleScriptTables:
    """Console-script names, module targets and distribution names.

    Reads ``[project.scripts]``, ``[project.gui-scripts]``, and every
    ``[project.entry-points.*]`` group from each ``pyproject.toml`` in the
    repo. In ``name = "pkg.module:func"`` the key is the launcher and the part
    before the colon is the module it imports; ``[project].name`` is the
    distribution. Best-effort: unparsable files are skipped. The pytest
    configs (``pytest.ini``, ``tox.ini``, ``setup.cfg`` and the same
    ``pyproject.toml``) and PHPUnit configs (``phpunit.xml``,
    ``phpunit.dist.xml``, ``phpunit.xml.dist``) come off this one walk, and so
    do the Vitest and Jest configs.
    """
    from repowise.core.fs_walk import iter_glob

    names: set[str] = set()
    modules: set[str] = set()
    distributions: set[str] = set()
    inits: set[str] = set()
    pytest_configs: list[tuple[str, dict]] = []
    unreadable: list[str] = []
    phpunit_configs: list[tuple[str, Any]] = []
    phpunit_unreadable: list[str] = []
    csproj_files: list[tuple[str, str]] = []
    js_configs: list[tuple[str, dict | None]] = []
    manifest_patterns = (
        *PYTEST_CONFIG_NAMES,
        *PHPUNIT_CONFIG_NAMES,
        *(JS_TEST_CONFIG_NAMES if js_test_configs else ()),
        "*.csproj",
    )
    try:
        config_files = list(
            iter_glob(repo_root, manifest_patterns, prune_nested_git=prune_nested_git)
        )
    except OSError:
        return ConsoleScriptTables(frozenset(), frozenset(), frozenset(), frozenset())
    for config_file in config_files:
        name = config_file.name
        if name.endswith(".csproj"):
            rel = config_file.relative_to(repo_root).as_posix()
            try:
                text = config_file.read_text(encoding="utf-8", errors="replace")
                csproj_files.append((rel, text))
            except Exception:
                csproj_files.append((rel, ""))
            continue
        rel = config_file.relative_to(repo_root).as_posix()
        if name in JS_TEST_CONFIG_NAMES:
            present, options = js_test_config(name, _read_text(config_file) or "")
            if present:
                js_configs.append((rel, options))
            continue
        if name in PHPUNIT_CONFIG_NAMES:
            try:
                text = config_file.read_text(encoding="utf-8")
                options = parse_phpunit_options(text, rel)
                if options is not None:
                    phpunit_configs.append((rel, options))
                else:
                    phpunit_unreadable.append(rel)
            except (OSError, UnicodeDecodeError, PhpunitConfigUnreadableError):
                phpunit_unreadable.append(rel)
        if name in PYTEST_CONFIG_NAMES:
            project, options, parsed = _read_python_config(config_file)
            if options is not None:
                pytest_configs.append((rel, options))
            if not parsed:
                unreadable.append(rel)
            if project is None:
                continue
            dist = project.get("name")
            if isinstance(dist, str) and dist.strip():
                distributions.add(dist.strip())
                if (init := _distribution_init(repo_root, config_file.parent, dist)) is not None:
                    inits.add(init)
            _add_script_targets(project, names, modules)
    judged_by = (
        sorted(modules),
        sorted(inits),
        pytest_configs,
        unreadable,
        phpunit_configs,
        phpunit_unreadable,
        csproj_files,
        js_configs,
    )
    return ConsoleScriptTables(
        frozenset(names),
        frozenset(modules),
        frozenset(distributions),
        frozenset(inits),
        pytest_roots(pytest_configs, unreadable),
        phpunit_roots(phpunit_configs, phpunit_unreadable),
        read_dotnet_test_projects(csproj_files),
        js_test_roots(js_configs),
        hashlib.sha256(repr(judged_by).encode("utf-8", "surrogatepass")).hexdigest(),
    )


def _distribution_init(repo_root: Path, base: Path, dist: str) -> str | None:
    """The distribution's import package ``__init__.py``, flat or ``src/`` layout.

    Ceiling: the import name is the normalised distribution name, so a package
    that installs under another name (``[tool.setuptools] packages``, hatch
    ``packages``) is not found; reading those tables is the upgrade path.
    """
    name = re.sub(r"[-.]+", "_", dist.strip()).lower()
    inits = (base / name / "__init__.py", base / "src" / name / "__init__.py")
    init = next((path for path in inits if path.is_file()), None)
    if init is None or not init.is_relative_to(repo_root):
        return None
    return init.relative_to(repo_root).as_posix()


def _read_python_config(config_file: Path) -> tuple[dict | None, dict | None, bool]:
    """``([project] table, pytest options, parsed)`` of one config.

    The first two are None if absent or unreadable; *parsed* is False when the
    file could not be read or parsed, so what it collects is unknown.
    """
    try:
        text = config_file.read_text(encoding="utf-8")
        if config_file.name != "pyproject.toml":
            return None, parse_pytest_options(config_file.name, text), True
        data = load_toml(text, config_file)
    except Exception:
        return None, None, False
    project = data.get("project")
    options = pytest_options(config_file.name, toml=data)
    return (project if isinstance(project, dict) else None), options, True


def _add_script_targets(project: dict, names: set[str], modules: set[str]) -> None:
    """Add one ``[project]`` table's launcher names and target modules."""
    # Other entry-point groups are plugin registrations, not launchers on PATH.
    groups = [(project.get("scripts"), True), (project.get("gui-scripts"), True)]
    entry_points = project.get("entry-points")
    if isinstance(entry_points, dict):
        groups.extend((group, False) for group in entry_points.values())
    for group, is_launcher in groups:
        if not isinstance(group, dict):
            continue
        if is_launcher:
            names.update(n.strip() for n in group if isinstance(n, str) and n.strip())
        modules.update(_target_modules(group.values()))


def _target_modules(targets: Iterable[object]) -> Iterator[str]:
    """The module part of each ``"pkg.module:func"`` target string."""
    for target in targets:
        if isinstance(target, str):
            module = target.split(":", 1)[0].strip()
            if module:
                yield module


def _is_console_script_target(rel_path: str, modules: frozenset[str]) -> bool:
    """True when *rel_path* is the file a console-script module target names.

    The repo-relative path is compared as a dot-boundary suffix because the
    dotted module omits source-root prefixes (``src/``, ``packages/*/src/``).
    Single-segment module names must match exactly, so a bare ``main`` target
    does not flag every ``main.py``.
    """
    if not modules or not rel_path.endswith(".py"):
        return False
    dotted = rel_path[: -len(".py")]
    if dotted.endswith("/__init__"):
        dotted = dotted[: -len("/__init__")]
    dotted = dotted.replace("/", ".")
    for module in modules:
        if dotted == module:
            return True
        if "." in module and dotted.endswith("." + module):
            return True
    return False


def _scan_package_dir(
    directory: Path,
    repo_root: Path,
    *,
    prune_nested_git: bool = True,
    is_pruned: Callable[[Path], bool],
) -> tuple[LanguageTag, list[str]]:
    """Primary language and entry-point paths for one package, in one walk.

    Both answers come off the same pass because they are derived from the same
    listing: language from the file extensions, entry points from the
    filenames. Read separately they cost two walks of a tree that can be the
    largest thing in the repo.

    ``is_pruned`` is the ignore-file layer :func:`~.package_roots.
    scan_package_roots` applies, required because ``walk_repo`` does not read
    ignore files: without it this would open files in gitignored build output
    and describe artifacts rather than the sources traversal indexes.
    """
    counts: dict[str, int] = {}
    entry_points: list[str] = []
    for path in _package_files(directory, repo_root, prune_nested_git, is_pruned):
        if path.name in _ENTRY_POINT_NAMES:
            entry_points.append(path.relative_to(repo_root).as_posix())
        lang = _detect_language(path)
        if lang not in ("unknown", "yaml", "json", "markdown", "toml"):
            counts[lang] = counts.get(lang, 0) + 1
    language: LanguageTag = "unknown"
    if counts:
        # Highest count wins; ties go to the alphabetically first name, since
        # walk order is filesystem-dependent.
        language = min(counts, key=lambda k: (-counts[k], k))  # type: ignore[assignment]
    return language, sorted(entry_points)


def _package_files(
    directory: Path,
    repo_root: Path,
    prune_nested_git: bool,
    is_pruned: Callable[[Path], bool],
) -> Iterator[Path]:
    """Every file under *directory* that the walk reaches; an OSError ends the listing."""
    try:
        for dirpath, dirnames, filenames in walk_repo(directory, prune_nested_git=prune_nested_git):
            # Prune in place so the walk never descends, matching
            # scan_package_roots. Candidates are repo-relative because
            # dir_chain_skipped tests each level against the repo root.
            rel_dir = dirpath.relative_to(repo_root)
            dirnames[:] = [d for d in dirnames if not is_pruned(rel_dir / d)]
            yield from (dirpath / fname for fname in filenames)
    except OSError:
        return


def _is_nested_git_repo(path: Path) -> bool:
    """Return True if *path* is itself a git repository.

    A directory is a git repository when it contains a ``.git`` entry,
    which may be a directory (regular repo) or a file (submodule, worktree,
    or external gitdir), hence ``exists()`` rather than ``is_dir()``.
    """
    try:
        return (path / ".git").exists()
    except OSError:
        return False


#: The userinfo of a scheme URL (``https://user:token@host/...``): a
#: credential a ``.gitmodules`` URL can carry, never stored or served.
#: Longest submodule URL kept; past it the URL is cut, never a reply's bulk.
_SUBMODULE_URL_MAX = 200


def _parse_gitmodules(repo_root: Path) -> dict[str, str]:
    """``.gitmodules`` as submodule path (POSIX-style, relative) -> URL.

    The URL is ``""`` when the entry has none, and loses every credential
    (:func:`~repowise.core.forges.remote.strip_credentials`). No interpolation,
    so a ``%20`` in one URL cannot cost the others; an entry that still fails
    keeps its path, which is what bounds the walk.
    """
    gitmodules = repo_root / ".gitmodules"
    if not gitmodules.exists():
        return {}
    from ..forges.remote import strip_credentials

    try:
        parser = configparser.ConfigParser(interpolation=None, strict=False)
        parser.read(str(gitmodules), encoding="utf-8")
    except Exception:
        log.warning("Failed to parse .gitmodules", path=str(gitmodules))
        return {}
    submodules: dict[str, str] = {}
    for section in parser.sections():
        path = parser.get(section, "path", fallback=None)
        if not path:
            continue
        url = parser.get(section, "url", fallback="").strip().strip('"')
        url = strip_credentials(url)[:_SUBMODULE_URL_MAX]
        submodules[path.strip().strip('"').replace("\\", "/")] = url
    return submodules


def _is_handwritten_source_name(name: str) -> bool:
    """Whether a file named *name* is source a person writes, never a build writes."""
    if name.endswith(_EMITTED_SUFFIXES):
        return False
    language = EXTENSION_TO_LANGUAGE.get(os.path.splitext(name)[1].lower())
    return language is not None and language not in _EMITTED_LANGUAGES


def is_output_dir(abs_dir: Path) -> bool:
    """Whether *abs_dir* is a build or report output root (see ``_OUTPUT_DIR_NAMES``).

    One listing of the directory itself, and only for an output-shaped name.
    An unlistable directory is not output: a deleted source package must still
    reach the change sources as deletions.
    """
    if abs_dir.name not in _OUTPUT_DIR_NAMES:
        return False
    try:
        with os.scandir(abs_dir) as entries:
            return not any(_is_handwritten_source_name(e.name) and e.is_file() for e in entries)
    except OSError:
        return False


def _compile_reincluded_patterns(lines: Iterable[str]) -> tuple[re.Pattern[str], ...]:
    """Compile '!' gitignore patterns to exact directory matchers.

    Standard GitWildMatchPattern appends recursive descendant wildcards
    (e.g. '.*$'), which would treat '!src/build/' as matching
    'src/build/node_modules/x.js'. Replacing the trailing descendant wildcard
    with an optional trailing slash ensures only the explicitly negated
    directory itself is re-included.
    """
    patterns: list[re.Pattern[str]] = []
    for line in lines:
        stripped = line.strip()
        if not stripped.startswith("!"):
            continue
        try:
            regex_str, _ = GitWildMatchPattern.pattern_to_regex(stripped)
            if regex_str:
                trimmed = re.sub(
                    r"(\(\?:\(\?P<ps_d>/\)\.\*\)\?|\(\?P<ps_d>/\)\.\*|/\.\*)\$$",
                    r"(?:/)?$",
                    regex_str,
                )
                patterns.append(re.compile(trimmed))
        except GitWildMatchPatternError:
            continue
    return tuple(patterns)


@functools.lru_cache(maxsize=1024)
def _compile_reincluded_file(filepath: str, mtime_ns: int) -> tuple[re.Pattern[str], ...]:
    try:
        lines = Path(filepath).read_text(encoding="utf-8", errors="ignore").splitlines()
        return _compile_reincluded_patterns(lines)
    except OSError:
        return ()


def _load_dir_reincluded_patterns(
    dirpath: Path, filename: str = REPOWISE_IGNORE_FILENAME
) -> tuple[re.Pattern[str], ...]:
    """Re-included directory patterns loaded from a directory's ignore file.

    Keyed by file path and modification time so changes to nested ignore files
    refresh automatically across traversals without stale cache hits.
    """
    ignore_file = dirpath / filename
    try:
        mtime_ns = ignore_file.stat().st_mtime_ns
    except OSError:
        return ()
    return _compile_reincluded_file(str(ignore_file), mtime_ns)


def _is_dir_reincluded(
    rel_dir: str,
    dirname: str,
    root_patterns: Sequence[re.Pattern[str]],
    parent_dir: Path | None = None,
    dir_ignore: _DirIgnore | None = None,
    extra_ignore_filename: str = REPOWISE_IGNORE_FILENAME,
) -> bool:
    """Whether directory *rel_dir* (POSIX, repo-relative) or *dirname* is re-included."""
    if any(pat.match(rel_dir) for pat in root_patterns):
        return True
    if dir_ignore is not None:
        return any(pat.match(dirname) for pat in dir_ignore.reincluded)
    if parent_dir is not None:
        return any(
            pat.match(dirname)
            for pat in _load_dir_reincluded_patterns(parent_dir, extra_ignore_filename)
        )
    return False


def _check_output_dir_cached(
    abs_dir: Path,
    is_leaf_file: bool,
    leaf_name: str,
    cache: dict[Path, bool] | None,
) -> bool:
    """Whether *abs_dir* is an output root, using *cache* when provided."""
    cached = None if cache is None else cache.get(abs_dir)
    if cached is None or (cached and is_leaf_file and _is_handwritten_source_name(leaf_name)):
        cached = is_output_dir(abs_dir)
        if cache is not None:
            cache[abs_dir] = cached
    return bool(cached)


def _resolve_root_reincluded_patterns(
    repo_root: Path | None,
    extra_exclude_patterns: Sequence[str] | None,
    extra_ignore_filename: str,
) -> tuple[re.Pattern[str], ...]:
    """Compile root negation patterns from ignore file and exclude patterns."""
    lines: list[str] | tuple[str, ...] = ()
    if repo_root is not None:
        lines = repowise_ignore_lines(repo_root, extra_ignore_filename)
    return _compile_reincluded_patterns((*lines, *(extra_exclude_patterns or ())))


def _is_segment_blocked(
    dirs: Sequence[str],
    depth: int,
    part: str,
    leaf_name: str,
    is_dir: bool,
    repo_root: Path | None,
    root_patterns: Sequence[re.Pattern[str]],
    dir_ignore: _DirIgnore | None,
    extra_ignore_filename: str,
    cache: dict[Path, bool] | None,
) -> bool:
    """Whether directory segment *part* at *depth* within *dirs* is blocked."""
    is_blocked_name = part in _BLOCKED_DIRS
    is_output_name = part in _OUTPUT_DIR_NAMES
    is_unity_name = part in UNITY_STATE_DIR_NAMES
    if not (is_blocked_name or is_output_name or is_unity_name):
        return False

    cur_rel = "/".join(dirs[:depth])
    parent_dir = None
    if repo_root is not None:
        parent_dir = repo_root if depth == 1 else repo_root.joinpath(*dirs[: depth - 1])
    active_dir_ignore = dir_ignore if (is_dir and depth == len(dirs)) else None
    if _is_dir_reincluded(
        cur_rel, part, root_patterns, parent_dir, active_dir_ignore, extra_ignore_filename
    ):
        return False

    if is_blocked_name or repo_root is None:
        return True

    abs_dir = repo_root.joinpath(*dirs[:depth])
    if is_unity_name:
        return is_unity_state_dir(abs_dir)
    is_leaf = not is_dir and depth == len(dirs)
    return _check_output_dir_cached(abs_dir, is_leaf, leaf_name, cache)


def in_blocked_dir(
    rel_path: str,
    repo_root: Path | None = None,
    cache: dict[Path, bool] | None = None,
    extra_exclude_patterns: Sequence[str] | None = None,
    reincluded_patterns: Sequence[re.Pattern[str]] | None = None,
    is_dir: bool = False,
    dir_ignore: _DirIgnore | None = None,
    extra_ignore_filename: str = REPOWISE_IGNORE_FILENAME,
) -> bool:
    """Whether a directory on *rel_path* (POSIX, repo-relative) is blocklisted.

    With no *repo_root* there is nothing to list, so every output-shaped name
    counts as output, the conservative answer. A caller checking many paths
    passes one *cache* for the batch, so each output-named directory is listed
    once. A hand-written file directly in a directory cached as output lists
    it again, since that file may be what makes it source; build output never
    has such a name, so a burst of it stays cached.

    A directory matched by a '!' pattern in .repowiseIgnore or
    extra_exclude_patterns is re-included and not considered blocked, unless a
    sub-directory beneath it is itself in the blocklist without its own
    negation pattern.
    """
    posix = rel_path.replace("\\", "/")
    parts = posix.split("/")
    dirs = parts if is_dir else parts[:-1]
    if not dirs:
        return False

    root_pats = reincluded_patterns
    if root_pats is None:
        root_pats = _resolve_root_reincluded_patterns(
            repo_root, extra_exclude_patterns, extra_ignore_filename
        )

    leaf_name = parts[-1] if not is_dir else ""
    return any(
        _is_segment_blocked(
            dirs,
            depth,
            part,
            leaf_name,
            is_dir,
            repo_root,
            root_pats,
            dir_ignore,
            extra_ignore_filename,
            cache,
        )
        for depth, part in enumerate(dirs, 1)
    )


#: The coarsest file time in use (FAT keeps even seconds).
_TIME_STEP_SECONDS = 2


def _with_file(listing: int, rel_str: str, stat: os.stat_result) -> int:
    """*listing* with one more file, the same in whatever order the files come."""
    line = f"{rel_str}\0{stat.st_mtime_ns} {stat.st_ctime_ns} {stat.st_size} {stat.st_ino}"
    digest = hashlib.blake2b(line.encode("utf-8", "surrogatepass"), digest_size=16).digest()
    return (listing + int.from_bytes(digest)) % (1 << 128)


class _Sniff(threading.local):
    """What this thread met on the file it describes."""

    failed = False
    """A read failed, so the answer may be another one next time."""
    asked_folder = False
    """The answer rests on the manifests in a folder, not only on the file."""


_SNIFF = _Sniff()


def is_repowise_output(
    abs_path: Path, rel_str: str, committed: Callable[[], str] | None = None
) -> bool:
    """Whether repowise wrote the whole file: an owned path, or a shared one holding only its part.

    A shared file (``CLAUDE.md``, ``.mcp.json``) with anything the user wrote
    stays indexed, repowise's block included, since the user's part is theirs.
    *committed* returns the file's text at ``HEAD``, so a working-tree check
    can tell repowise's refresh of a tracked file from the user's edit; it is
    only called for a managed file.
    """
    if _OWNED_SPEC.match_file(rel_str):
        return True
    if rel_str not in _MANAGED_FILES:
        return False
    try:
        text = abs_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return False
    return only_repowise_differs(rel_str, committed() if committed else "", text)


def _last_part(posix: str) -> str:
    """``Path(posix).parts[-1]``, or ``""`` when there are no parts, from the string.

    A last segment that is neither empty nor ``.`` is what pathlib would name.
    A trailing slash or dot, a bare root, and the shapes Windows reads as a
    drive or a share (a colon, a leading ``//``) are left to pathlib.
    """
    name = posix.rpartition("/")[2]
    if name and name != "." and ":" not in posix and not posix.startswith("//"):
        return name
    parts = Path(posix).parts
    return parts[-1] if parts else ""


def _name_suffix(name: str) -> str:
    """``Path(name).suffix`` for one path segment, from the string.

    A name that starts or ends with a dot is left to pathlib, whose answer
    for both changed in Python 3.14.
    """
    if name.startswith(".") or name.endswith("."):
        return Path(name).suffix
    dot = name.rfind(".")
    return name[dot:] if dot > 0 else ""


def is_candidate_source_path(
    rel_path: str,
    repo_root: Path | None = None,
    cache: dict[Path, bool] | None = None,
    extra_exclude_patterns: Sequence[str] | None = None,
    extra_ignore_filename: str = REPOWISE_IGNORE_FILENAME,
    source: bytes | None = None,
) -> bool:
    """Whether *rel_path* is shaped like a file this repo would index.

    Path-shape check: the directory blocklist, blocked extensions/filename
    patterns, known-language extensions and registered document-extractor
    claims. A ``True`` answer means "worth handing to the pipeline", never
    "will be indexed"; :class:`FileTraverser` still applies the full test.
    The only disk access is the output-directory listing of
    :func:`in_blocked_dir`, given *repo_root* (and memoized in *cache* when
    given), plus one first-line read for an extensionless path (see below).

    It serves the change sources that only see a path: the working-tree diff
    and the file watcher.

    Extensionless paths are decided by their shebang, the same signal
    :class:`FileTraverser` indexes them by (#5787): a supported shebang in
    the first line counts, anything else stays out. The bytes come from
    *source* when the caller already holds them — a deleted file's committed
    blob — else the first line is read from disk under *repo_root*; with
    neither, there is nothing to decide from and the answer is ``False``.
    Extensioned paths are still decided from the path alone, with no read,
    and blocked dirs and ignore rules are unchanged.
    """
    posix = rel_path.replace("\\", "/")
    name = _last_part(posix)
    if not name:
        return False
    if in_blocked_dir(
        posix,
        repo_root,
        cache,
        extra_exclude_patterns=extra_exclude_patterns,
        extra_ignore_filename=extra_ignore_filename,
    ):
        return False

    if name in SPECIAL_FILENAMES or _language_from_name_suffix(name) or is_legacy_flow_path(posix):
        return True

    suffix = _name_suffix(name).lower()
    if suffix in _BLOCKED_EXTENSIONS:
        return False
    if _BLOCKED_FILENAME_SPEC.match_file(name):
        return False
    if suffix in EXTENSION_TO_LANGUAGE or is_aura_markup_path(posix):
        return True
    from .document_extractors import document_extractor_claims

    if suffix in document_extractor_claims():
        return True
    if suffix:
        return False
    # Extensionless: the traverser indexes these from their shebang, so a
    # path-only filter would drop every edit to an indexed script
    # (``bin/tool``). Only the first line is read; the caller-supplied bytes
    # win, so a file already deleted from disk still answers from what it
    # was. Without bytes or a root to read from, the answer stays ``False``.
    if source is not None:
        return _detect_by_shebang(Path(posix), source) != "unknown"
    if repo_root is None:
        return False
    return _detect_by_shebang(repo_root / posix) != "unknown"


def _own_gitignore_verdict(spec: pathspec.PathSpec, path: str) -> bool | None:
    """The last rule matching *path* itself: True ignore, False ``!``, None no rule.

    pathspec lets every rule match what lies below the path it names, so
    ``!src/`` also matches ``src/a.py``. Git matches a rule against a path and
    reaches the files below only by excluding their directory, so a ``!`` for
    a directory never re-includes the files in it. A match that runs past the
    path (``ps_d``, the group pathspec puts on that tail) is not the path's own.
    A ``dir/**`` rule has no such group and names what is in ``dir``, so it is
    tried without the closing slash, which ``dir`` itself then fails.
    """
    for pattern in reversed(spec.patterns):
        if pattern.include is None or pattern.regex is None:
            continue
        match = pattern.regex.match(path)
        if match is None:
            continue
        if "ps_d" not in pattern.regex.groupindex:
            if pattern.regex.match(path.removesuffix("/")):
                return pattern.include
        elif match.group("ps_d") is None or match.end("ps_d") == len(path):
            return pattern.include
    return None


def _compile_gitignore(lines: Iterable[str]) -> pathspec.PathSpec:
    """Build a gitwildmatch ``PathSpec``, tolerating malformed patterns.

    Git accepts some ignore lines that ``pathspec`` rejects, such as a trailing
    backslash, and ``PathSpec.from_lines`` would raise on the first one. Each
    line is compiled on its own and only the offending ones are skipped.
    """
    patterns: list[GitWildMatchPattern] = []
    for line in lines:
        if not line:
            continue
        try:
            patterns.append(GitWildMatchPattern(line))
        except GitWildMatchPatternError:
            log.warning("skipping malformed gitignore pattern", pattern=line)
    return pathspec.PathSpec(patterns)


def load_gitignore_spec(repo_root: Path) -> pathspec.PathSpec:
    """Root ignore spec: ``.gitignore`` merged with ``.git/info/exclude``.

    ``info/exclude`` is git's local-only ignore file; paths excluded there
    must stay out of the index as they stay out of ``git status``.

    Public because :mod:`repowise.core.fs_walk` does not read ignore files, so
    every repo-wide scan that must respect them pairs its walk with this spec.
    """
    lines: list[str] = []
    for ignore_file in (
        repo_root / ".gitignore",
        repo_root / ".git" / "info" / "exclude",
    ):
        if ignore_file.exists():
            lines.extend(ignore_file.read_text(encoding="utf-8", errors="ignore").splitlines())
    return _compile_gitignore(lines)


def repowise_ignore_lines(root: Path, filename: str = REPOWISE_IGNORE_FILENAME) -> list[str]:
    """The lines of the ignore file *filename* at *root*; [] when absent or unreadable.

    The one reader of a root ``.repowiseIgnore``: the traverser, the git
    indexer, query-time exclusion and the health reads all take its rules from
    here, so a file the walk skips never comes back through another surface.
    """
    try:
        return (root / filename).read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return []


def load_extra_ignore_spec(repo_root: Path, filename: str) -> pathspec.PathSpec:
    """The ignore file *filename* at *repo_root* as a spec; empty when absent."""
    return _compile_gitignore(repowise_ignore_lines(repo_root, filename))
