"""tsconfig.json / jsconfig.json path-alias resolver for the dependency graph.

Discovers all TypeScript/JavaScript compiler configs in a repository, resolves
``extends`` chains (following TypeScript semantics), and provides per-import
alias resolution that ``GraphBuilder._resolve_import()`` calls before falling
back to the ``external:`` classification.

Design constraints:
  - Configs are fixed after ``__init__``; the only later state is idempotent
    memo caches, so one instance is safe to share across files and threads.
  - Per-import resolution is O(k) prefix matching + set lookups, where k is
    the number of alias patterns. Candidate paths are checked against a
    once-per-directory listing, not one filesystem call per candidate.
  - Fully backwards-compatible: if no tsconfig/jsconfig and no Vite alias is
    found in the repo, ``resolve()`` always returns ``None``.
  - Pattern matching follows TypeScript's exact semantics:
      1. Exact matches before wildcard matches.
      2. Wildcard matches sorted by prefix length descending (most specific wins).
      3. Candidates tried left-to-right; first hit wins.
      4. ``baseUrl``-only fallback when no ``paths`` entry matches.
  - A Vite config's ``resolve.alias`` (:mod:`.vite_aliases`) applies to the
    files under its directory, tried after the tsconfig ``paths`` and
    ``baseUrl``, so a checked-in tsconfig keeps the first word.
  - ``@/`` that no tsconfig or Vite alias claims is the importer's package
    ``src/`` (:meth:`TsconfigResolver.resolve_src_alias`), the alias Vue CLI
    builds in and Vue starters write.
"""

from __future__ import annotations

import json
import os
import posixpath
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import structlog

from repowise.core.config_text import load_json
from repowise.core.fs_walk import _is_reparse_point
from repowise.core.one_file import only_this_file

from .models import TS_JS_LANGUAGES
from .vite_aliases import VITE_CONFIG_GLOBS, config_load_order, is_vite_config, vite_aliases

log = structlog.get_logger(__name__)

# Extensions probed in TypeScript module resolution order. The SFC extensions
# trail the real TS/JS ones so a genuine ``.ts`` always wins, but they must be
# present: a Vue/Nuxt app aliases ``@/* -> src/*`` in jsconfig.json and then
# lazy-loads every route as ``import('@/views/user/profile')`` with no
# extension. Without ``.vue`` here that specifier resolved to nothing, the
# component carried no inbound edge, and the whole route table read as dead.
_TS_EXTENSIONS = (
    ".ts",
    ".tsx",
    ".mts",
    ".cts",
    ".js",
    ".jsx",
    ".vue",
    ".svelte",
    ".astro",
)
_INDEX_FILES = (
    "index.ts",
    "index.tsx",
    "index.mts",
    "index.cts",
    "index.js",
    "index.jsx",
    "index.vue",
    "index.svelte",
    "index.astro",
)
# The source extensions the compiler tries for each extension it emits, in its
# order (``tryAddingExtensions`` of the compiler). TypeScript's ESM convention
# writes the emitted extension, so ``store.js`` names ``store.ts``.
_SOURCES_OF_EMITTED = {
    ".js": (".ts", ".tsx"),
    ".jsx": (".tsx", ".ts"),
    ".mjs": (".mts",),
    ".cjs": (".cts",),
}


def _append_unique_project(
    projects: list[ProjectConfig],
    seen_configs: set[Path],
    project: ProjectConfig,
) -> None:
    """Append *project* unless its config path has already been recorded."""
    if project.config.config_path not in seen_configs:
        seen_configs.add(project.config.config_path)
        projects.append(project)


def source_names_of_written(path: str) -> tuple[str, ...]:
    """The source files a path written with an emitted extension may name, in probe order.

    ``store.js`` gives ``store.ts`` and ``store.tsx``; ``store.jsx`` gives ``store.tsx``
    and ``store.ts``; ``store.mjs`` gives ``store.mts`` only and ``store.cjs`` gives
    ``store.cts`` only, as the compiler pairs them. The caller probes them after the
    path as written, so a real ``store.js`` wins. Any other extension (``socket.io-client``,
    ``close.svg``) and a leading dot alone (``.env``) give nothing: the part after the last
    dot is then no emitted extension, and a real multi-dot stem (``foo.config``) is never
    cut short.
    """
    head, slash, name = path.rpartition("/")
    stem, dot, extension = name.rpartition(".")
    if not (dot and stem):
        return ()
    sources = _SOURCES_OF_EMITTED.get(f".{extension}", ())
    return tuple(f"{head}{slash}{stem}{ext}" for ext in sources)


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ResolvedConfig:
    """Fully-resolved compiler options for one tsconfig/jsconfig file.

    All paths stored as absolute :class:`Path` objects; conversion to
    repo-relative POSIX strings happens at resolution time when the
    ``path_set`` is available.
    """

    config_path: Path
    base_url: Path | None
    path_entries: list[tuple[str, list[str]]] = field(default_factory=list)
    """Ordered ``(alias_pattern, [abs_path_template, ...])`` pairs.

    Exact patterns (no ``*``) come first, then wildcard patterns sorted
    by prefix length descending so the most specific match wins.
    """


@dataclass(frozen=True)
class ProjectConfig:
    """A config together with the source files it compiles.

    A solution-style tsconfig (``"files": []`` plus ``"references"``) owns no
    files itself; each source file takes its options from the referenced
    project whose ``files``/``include`` cover it, as ``tsc --build`` does.
    """

    config: ResolvedConfig
    files: frozenset[str]
    """Absolute POSIX paths listed in ``files``."""
    include: re.Pattern[str] | None
    exclude: re.Pattern[str] | None

    def owns(self, source_file: str) -> bool:
        """Whether *source_file* (an absolute POSIX path) belongs to this project."""
        if source_file in self.files:
            return True
        if self.include is None or not self.include.fullmatch(source_file):
            return False
        return self.exclude is None or not self.exclude.fullmatch(source_file)


# ---------------------------------------------------------------------------
# Resolver
# ---------------------------------------------------------------------------


class TsconfigResolver:
    """Discovers and caches tsconfig/jsconfig alias configurations.

    Instantiate once per ``GraphBuilder.build()`` invocation, passing the
    complete ``path_set`` so that extension probing can check membership.

    Args:
        repo_path: Absolute path to the repository root.
        path_set: Set of POSIX-relative file paths known to the graph builder.
        prune_nested_git: Skip nested git repos during config discovery
            (set False when the pipeline runs with ``--include-submodules``).
    """

    def __init__(
        self, repo_path: Path, path_set: set[str], *, prune_nested_git: bool = True
    ) -> None:
        self._repo_path = repo_path.resolve()
        self._path_set = path_set
        self._prune_nested_git = prune_nested_git

        # directory (absolute) -> ResolvedConfig
        self._dir_to_config: dict[Path, ResolvedConfig] = {}

        # solution-style config path -> the projects it references, in order
        self._config_projects: dict[Path, list[ProjectConfig]] = {}

        # Per-config memo caches so shared extends / references graphs stay O(V + E).
        self._parsed_configs: dict[Path, dict[str, Any] | None] = {}
        self._resolved_configs: dict[Path, ResolvedConfig | None] = {}
        self._projects: dict[Path, ProjectConfig] = {}
        self._ref_projects_cache: dict[Path, list[ProjectConfig]] = {}

        # source-file directory -> applicable ResolvedConfig (or None)
        self._file_config_cache: dict[Path, ResolvedConfig | None] = {}

        # Vite config directory (absolute) -> its ``resolve.alias`` entries,
        # in the same ``(alias_pattern, [abs_template])`` form as ``paths``.
        self._dir_to_vite_entries: dict[Path, list[tuple[str, list[str]]]] = {}
        self._vite_entries_cache: dict[Path, list[tuple[str, list[str]]] | None] = {}

        # source-file directory -> nearest directory holding a package.json
        self._package_dirs: dict[Path, Path | None] = {}

        # Probe caches (see ``_probe``): directory -> resolved directory,
        # resolved directory -> its listing and its repo-relative prefix.
        # Files are assumed not to move while one resolver is alive.
        self._real_dirs: dict[str, Path] = {}
        self._listings: dict[str, tuple[dict[str, bool], frozenset[str]] | None] = {}
        self._dir_prefixes: dict[str, str | None] = {}

        # Every config file read, including ``extends`` and ``references``
        # targets of any name, and every relative ``extends`` target looked
        # for: a graph patch must not treat their edits, or their adding and
        # removal, as inert.
        self.read_paths: set[Path] = set()

        self._discover_configs()
        log.info(
            "tsconfig_resolver_ready",
            configs=len(self._dir_to_config),
            vite_alias_configs=len(self._dir_to_vite_entries),
        )

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def resolve(
        self,
        module_path: str,
        importer_abs_path: str,
    ) -> str | None:
        """Attempt to resolve a non-relative TS/JS import via path aliases.

        Returns a POSIX-relative-to-repo-root path if resolved, else ``None``.

        Algorithm:
        1. Find applicable config by walking up from the importer's directory.
        2. Try alias patterns (exact first, then wildcards by specificity).
        3. For each match try candidate templates left-to-right.
        4. For each template try file extensions + index files, then the
           source file of an emitted extension (``x.js`` is ``x.ts``).
        5. If no alias matched but ``baseUrl`` is set, try ``baseUrl + specifier``.
        6. Then the nearest Vite config's ``resolve.alias`` entries, the same way.
        7. Return the first hit found in ``path_set``, or ``None``.
        """
        importer = Path(importer_abs_path)
        config = self._find_config_for_file(importer)
        if config is not None:
            # Step 1: try path alias entries.
            resolved = self._resolve_entries(config.path_entries, module_path)
            if resolved is not None:
                return resolved

            # Step 2: baseUrl-only fallback.
            if config.base_url is not None:
                resolved = self._try_extensions(config.base_url / module_path)
                if resolved is not None:
                    return resolved

        # Step 3: Vite ``resolve.alias``.
        vite_entries = self._vite_entries_for(importer)
        if vite_entries:
            return self._resolve_entries(vite_entries, module_path, first_match_decides=True)

        return None

    def resolve_src_alias(self, module_path: str, importer_abs_path: str) -> str | None:
        """``@/x`` as ``src/x`` of the importer's package, when no alias claims ``@/``.

        Vue CLI defines ``@`` as the project's ``src`` with no config at all,
        and Vue and Vite starters write the same alias into a config this
        resolver may not read (``vue.config.js``, a webpack config). No npm
        package is named ``@/...`` (a scope needs a name), so the specifier is
        always an alias. The package is the nearest directory with a
        ``package.json`` whose ``src/`` holds the importer, else the nearest
        one above it, and only a file that exists inside ``src/`` counts.

        Left alone, as their own config decides: a tsconfig ``paths`` pattern
        matching the specifier (even one mapping to no file), any file under a
        Vite config (Vite has no ``@`` of its own, so the config declares it,
        perhaps in a form not read here), and a Nuxt or SvelteKit package. An
        importer ``code_origin`` calls an example, a vendored copy or generated
        code gets no edge into the package it sits in.
        Ceiling: a webpack ``resolve.alias`` mapping ``@`` elsewhere is not
        read, and adding or removing a ``package.json`` re-resolves only on a
        full build.
        """
        rest = module_path[2:]
        if not module_path.startswith("@/") or not _plain_subpath(rest):
            return None
        importer = Path(importer_abs_path)
        if self._vite_entries_for(importer) is not None or self._paths_claim(importer, module_path):
            return None
        package = self._src_owner(self._resolved_dir(importer.parent))
        if package is None or self._framework_aliases(package) or not self._first_party(importer):
            return None
        return self._try_extensions(package / "src" / rest)

    def _vite_entries_for(self, importer: Path) -> list[tuple[str, list[str]]] | None:
        """The ``resolve.alias`` entries of the Vite config nearest *importer*."""
        if not self._dir_to_vite_entries:
            return None
        directory = self._resolved_dir(importer.parent)
        return self._nearest(directory, self._dir_to_vite_entries, self._vite_entries_cache)

    def _paths_claim(self, importer: Path, module_path: str) -> bool:
        """Does a tsconfig ``paths`` pattern apply to *module_path*?"""
        config = self._find_config_for_file(importer)
        entries = config.path_entries if config is not None else ()
        return any(self._match_alias(pattern, module_path) is not None for pattern, _ in entries)

    def _framework_aliases(self, package: Path) -> bool:
        """Does *package* hold a Nuxt or SvelteKit config, whose framework declares ``@``?"""
        listing = self._listing(package)
        names = listing[0] if listing is not None else {}
        return any(name.startswith(_FRAMEWORK_CONFIG_PREFIXES) for name in names)

    def _first_party(self, importer: Path) -> bool:
        """Is *importer* production or test code by :mod:`repowise.core.code_origin`?"""
        # Deferred: code_origin reads the language registry, which imports ingestion.
        from repowise.core.code_origin import path_origin

        prefix = self._repo_prefix(self._resolved_dir(importer.parent))
        if prefix is None:
            return False
        return path_origin(f"{prefix}/{importer.name}" if prefix else importer.name) in ("production", "test")

    def _src_owner(self, directory: Path) -> Path | None:
        """The package whose ``src/`` holds *directory*, else the nearest package above it."""
        nearest = self._package_dir(directory)
        package = nearest
        while package is not None:
            if directory.is_relative_to(package / "src"):
                return package
            package = None if package == self._repo_path else self._package_dir(package.parent)
        return nearest

    def _package_dir(self, directory: Path) -> Path | None:
        """The nearest directory at or above *directory* in the repo with a ``package.json``."""
        if directory in self._package_dirs:
            return self._package_dirs[directory]
        listing = self._listing(directory)
        if listing is not None and "package.json" in listing[0]:
            found: Path | None = directory
        elif directory == self._repo_path or not directory.is_relative_to(self._repo_path):
            found = None
        else:
            found = self._package_dir(directory.parent)
        self._package_dirs[directory] = found
        return found

    def _resolve_entries(
        self,
        entries: list[tuple[str, list[str]]],
        module_path: str,
        *,
        first_match_decides: bool = False,
    ) -> str | None:
        """The first file an alias entry maps *module_path* to, trying entries in order.

        TypeScript moves on to the next matching pattern when one maps to no
        file; Vite (*first_match_decides*) stops at the first matching entry.
        """
        for alias_pattern, candidate_templates in entries:
            captured = self._match_alias(alias_pattern, module_path)
            if captured is None:
                continue
            for template in candidate_templates:
                resolved = self._apply_template(template, captured)
                if resolved is not None:
                    return resolved
            if first_match_decides:
                return None
        return None

    # ------------------------------------------------------------------
    # Config discovery
    # ------------------------------------------------------------------

    def _discover_configs(self) -> None:
        """Find all tsconfig/jsconfig files, parse and resolve ``extends``."""
        # Group candidates by directory, assign priority (lower = higher).
        dir_candidates: dict[Path, list[tuple[int, Path]]] = {}

        from repowise.core.fs_walk import iter_glob

        vite_configs: list[Path] = []
        for config_file in iter_glob(
            self._repo_path,
            ("tsconfig*.json", "jsconfig.json", *VITE_CONFIG_GLOBS),
            prune_nested_git=self._prune_nested_git,
        ):
            name = config_file.name
            if is_vite_config(name):
                vite_configs.append(config_file)
                continue
            if name == "tsconfig.json":
                priority = 0
            elif name.startswith("tsconfig") and name.endswith(".json"):
                priority = 1
            elif name == "jsconfig.json":
                priority = 2
            else:
                continue
            directory = config_file.parent.resolve()
            dir_candidates.setdefault(directory, []).append((priority, config_file))

        for directory, candidates in dir_candidates.items():
            candidates.sort(key=lambda x: x[0])
            _, config_file = candidates[0]
            with only_this_file("path aliases", config_file):
                resolved = self._load_and_resolve(config_file.resolve(), visited=frozenset())
                if resolved is not None:
                    self._dir_to_config[directory] = resolved
                    projects = self._load_references(resolved, visited=frozenset())
                    if projects:
                        self._config_projects[resolved.config_path] = projects

        # Per directory, the one ``vite.config.*`` Vite loads and the one
        # ``vitest.config.*`` Vitest loads, Vite's first; the first entry for an
        # alias wins, as it does inside one config. Ceiling: Vitest alone loads
        # ``vitest.config.*``, but the graph keeps one resolution per import, so
        # a test-only alias that maps a ``find`` elsewhere than the app's is not
        # followed.
        loaded: set[tuple[Path, str]] = set()
        for config_file in sorted(
            vite_configs, key=lambda p: (str(p.parent), config_load_order(p.name))
        ):
            directory = config_file.parent.resolve()
            tool = config_load_order(config_file.name)[0]
            if (directory, tool) in loaded:
                continue
            loaded.add((directory, tool))
            # Recorded even when empty: the nearest Vite config answers for the
            # files under it, and an ancestor's aliases never apply there.
            entries = self._vite_alias_entries(config_file.resolve())
            merged = self._dir_to_vite_entries.setdefault(directory, [])
            seen = {pattern for pattern, _ in merged}
            merged.extend(e for e in entries if e[0] not in seen)

    def _vite_alias_entries(self, config_path: Path) -> list[tuple[str, list[str]]]:
        """A Vite config's ``resolve.alias`` as ``paths``-style entries, in its order.

        ``"@": X`` becomes ``@ -> X`` and ``@/* -> X/*``: Vite matches a string
        ``find`` whole or followed by ``/``, first entry first. An entry whose
        replacement is not read keeps its patterns with no candidates, so it
        still stops the search for the specifiers it matches.
        """
        self.read_paths.add(config_path)
        try:
            text = config_path.read_bytes()
        except OSError:
            return []
        entries: list[tuple[str, list[str]]] = []
        for find, target in vite_aliases(text, config_path.parent):
            if "*" in find:
                continue
            template = str(target.resolve()) if target is not None else None
            if template is None or "*" in template:
                entries += [(find, []), (find + "/*", [])]
            else:
                entries += [(find, [template]), (find + "/*", [template + "/*"])]
        return entries

    # ------------------------------------------------------------------
    # Project references
    # ------------------------------------------------------------------

    def _load_references(
        self,
        config: ResolvedConfig,
        visited: frozenset[Path],
    ) -> list[ProjectConfig]:
        """Return the projects a config points at through ``references``.

        A referenced config that is itself a solution contributes its own
        references in its place. The config is listed first when it compiles
        files of its own, so those keep its options.
        """
        projects, _ = self._expand_references(config, visited)
        return projects

    def _expand_references(
        self,
        config: ResolvedConfig,
        visited: frozenset[Path],
    ) -> tuple[list[ProjectConfig], frozenset[Path]]:
        """Expand ``references`` for *config*, memoizing when no ancestor cycle blocks it."""
        config_path = config.config_path
        if config_path in visited:
            return [], frozenset({config_path})
        if config_path in self._ref_projects_cache:
            return self._ref_projects_cache[config_path], frozenset()

        data = self._read_config(config_path)
        references = data.get("references") if data else None
        if not isinstance(references, list):
            self._ref_projects_cache[config_path] = []
            return [], frozenset()

        projects: list[ProjectConfig] = []
        seen_configs: set[Path] = set()
        own = self._project(config)
        if own is not None and (own.files or own.include is not None):
            _append_unique_project(projects, seen_configs, own)

        blocked = self._collect_child_references(
            config_path.parent, references, visited | {config_path}, projects, seen_configs
        )
        blocked.discard(config_path)
        if not blocked:
            self._ref_projects_cache[config_path] = projects
        return projects, frozenset(blocked)

    def _collect_child_references(
        self,
        config_dir: Path,
        references: list[Any],
        visited: frozenset[Path],
        projects: list[ProjectConfig],
        seen_configs: set[Path],
    ) -> set[Path]:
        """Collect unique referenced projects and ancestor cycle hits for *references*."""
        # Track strict ancestors hit by cycle back-edges so partial results
        # from a truncated traversal are never poisoned into the global cache.
        blocked: set[Path] = set()
        for reference in references:
            resolved = self._resolve_reference_target(config_dir, reference)
            if resolved is None:
                continue
            nested, child_blocked = self._expand_references(resolved, visited)
            blocked.update(child_blocked)
            if nested:
                for nested_project in nested:
                    _append_unique_project(projects, seen_configs, nested_project)
            elif (ref_project := self._project(resolved)) is not None:
                _append_unique_project(projects, seen_configs, ref_project)
        return blocked

    def _resolve_reference_target(
        self, config_dir: Path, reference: object
    ) -> ResolvedConfig | None:
        """Resolve one tsconfig ``references`` entry to its :class:`ResolvedConfig`."""
        ref_path = reference.get("path") if isinstance(reference, dict) else None
        if not isinstance(ref_path, str):
            return None
        target = (config_dir / ref_path).resolve()
        if target.is_dir():
            target = target / "tsconfig.json"
        if not target.is_file():
            return None
        return self._load_and_resolve(target, visited=frozenset())

    def _project(self, config: ResolvedConfig) -> ProjectConfig | None:
        """Build the :class:`ProjectConfig` for *config* from its file lists."""
        if config.config_path in self._projects:
            return self._projects[config.config_path]
        files, include, exclude = self._file_lists(config.config_path, visited=frozenset())
        if include is None:
            # TypeScript includes everything only when ``files`` is absent too.
            include = [] if files is not None else [(config.config_path.parent / "**/*").as_posix()]
        project = ProjectConfig(
            config=config,
            files=frozenset(files or ()),
            include=_glob_regex(include, subtree=False),
            exclude=_glob_regex(exclude or [], subtree=True),
        )
        self._projects[config.config_path] = project
        return project

    def _file_lists(
        self,
        config_path: Path,
        visited: frozenset[Path],
    ) -> tuple[list[str] | None, list[str] | None, list[str] | None]:
        """Return ``files``, ``include`` and ``exclude`` as absolute POSIX paths.

        Each is inherited through a relative ``extends`` when the config does
        not set it, and stays relative to the config that defines it.
        """
        if config_path in visited:
            return None, None, None
        data = self._read_config(config_path)
        if data is None:
            return None, None, None

        config_dir = config_path.parent
        inherited: tuple[list[str] | None, ...] = (None, None, None)
        extends_val = data.get("extends")
        if isinstance(extends_val, str) and extends_val.startswith("."):
            parent = (config_dir / extends_val).resolve()
            if not parent.suffix:
                parent = parent.with_suffix(".json")
            if parent.is_file():
                inherited = self._file_lists(parent, visited | {config_path})

        lists: list[list[str] | None] = []
        for key, parent_value in zip(("files", "include", "exclude"), inherited, strict=True):
            value = data.get(key)
            if isinstance(value, list):
                lists.append(
                    [
                        posixpath.normpath((config_dir / entry).as_posix())
                        for entry in value
                        if isinstance(entry, str)
                    ]
                )
            else:
                lists.append(parent_value)
        return lists[0], lists[1], lists[2]

    # ------------------------------------------------------------------
    # Config loading & extends resolution
    # ------------------------------------------------------------------

    def _load_and_resolve(
        self,
        config_path: Path,
        visited: frozenset[Path],
    ) -> ResolvedConfig | None:
        """Load one config, follow ``extends``, return :class:`ResolvedConfig`.

        TypeScript semantics:
        - Child ``paths`` completely overrides parent (no merge).
        - Child ``baseUrl`` overrides parent.
        - ``baseUrl`` is resolved relative to the config that defines it.
        """
        resolved, _ = self._load_and_resolve_with_cycles(config_path, visited)
        return resolved

    def _load_and_resolve_with_cycles(
        self,
        config_path: Path,
        visited: frozenset[Path],
    ) -> tuple[ResolvedConfig | None, frozenset[Path]]:
        """Resolve one config and report ancestor cycle hits that bounded ``extends``."""
        config_path = config_path.resolve()
        if config_path in visited:
            log.warning("circular_tsconfig_extends", path=str(config_path))
            return None, frozenset({config_path})
        if config_path in self._resolved_configs:
            return self._resolved_configs[config_path], frozenset()
        next_visited = visited | {config_path}

        data = self._read_config(config_path)
        if data is None:
            self._resolved_configs[config_path] = None
            return None, frozenset()

        config_dir = config_path.parent
        parent: ResolvedConfig | None = None
        parent_blocked: frozenset[Path] = frozenset()
        extends_val = data.get("extends")
        if isinstance(extends_val, str):
            parent, parent_blocked = self._resolve_extends(extends_val, config_dir, next_visited)

        effective_base_url, path_entries = self._effective_compiler_options(
            data, config_dir, parent
        )
        resolved = ResolvedConfig(
            config_path=config_path,
            base_url=effective_base_url,
            path_entries=path_entries,
        )
        blocked = parent_blocked - {config_path}
        if not blocked:
            self._resolved_configs[config_path] = resolved
        return resolved, blocked

    def _effective_compiler_options(
        self,
        data: dict[str, Any],
        config_dir: Path,
        parent: ResolvedConfig | None,
    ) -> tuple[Path | None, list[tuple[str, list[str]]]]:
        """Compute ``baseUrl`` and ``paths`` after inheriting from *parent*."""
        compiler_options = data.get("compilerOptions", {})
        if not isinstance(compiler_options, dict):
            compiler_options = {}

        own_base_url_str = compiler_options.get("baseUrl")
        if isinstance(own_base_url_str, str):
            effective_base_url: Path | None = (config_dir / own_base_url_str).resolve()
        else:
            effective_base_url = parent.base_url if parent is not None else None

        own_paths = compiler_options.get("paths")
        if isinstance(own_paths, dict):
            path_entries = self._build_path_entries(own_paths, effective_base_url, config_dir)
        elif parent is not None:
            path_entries = parent.path_entries
        else:
            path_entries = []

        return effective_base_url, path_entries

    def _resolve_extends(
        self,
        extends_val: str,
        config_dir: Path,
        visited: frozenset[Path],
    ) -> tuple[ResolvedConfig | None, frozenset[Path]]:
        """Resolve an ``extends`` value to a :class:`ResolvedConfig`.

        Handles relative paths, bare node_modules specifiers, and
        scoped packages.
        """
        if extends_val.startswith("."):
            candidate = (config_dir / extends_val).resolve()
            if not candidate.suffix:
                candidate = candidate.with_suffix(".json")
            self.read_paths.add(candidate)
            if candidate.exists():
                return self._load_and_resolve_with_cycles(candidate, visited)
            return None, frozenset()

        # Bare package / scoped package: look in node_modules.
        for search_dir in (config_dir, self._repo_path):
            node_modules = search_dir / "node_modules"
            if not node_modules.exists():
                continue
            candidate = node_modules / extends_val
            if not candidate.suffix:
                if candidate.is_dir():
                    # Check package.json for a tsconfig pointer.
                    pkg_json = candidate / "package.json"
                    if pkg_json.exists():
                        try:
                            pkg_data = load_json(
                                pkg_json.read_text(encoding="utf-8", errors="ignore"), pkg_json
                            )
                            tsconfig_field = pkg_data.get("tsconfig")
                            if isinstance(tsconfig_field, str):
                                candidate = (candidate / tsconfig_field).resolve()
                            else:
                                candidate = candidate / "tsconfig.json"
                        except Exception:
                            candidate = candidate / "tsconfig.json"
                    else:
                        candidate = candidate / "tsconfig.json"
                else:
                    candidate = candidate.with_suffix(".json")
            candidate = candidate.resolve()
            if candidate.exists():
                return self._load_and_resolve_with_cycles(candidate, visited)

        log.debug(
            "tsconfig_extends_not_found",
            extends=extends_val,
            from_dir=str(config_dir),
        )
        return None, frozenset()

    # ------------------------------------------------------------------
    # Path entry building
    # ------------------------------------------------------------------

    def _build_path_entries(
        self,
        paths: dict[str, Any],
        base_url: Path | None,
        config_dir: Path,
    ) -> list[tuple[str, list[str]]]:
        """Convert ``compilerOptions.paths`` to sorted alias entries.

        Ordering:
        1. Exact patterns (no ``*``) first.
        2. Wildcard patterns sorted by prefix length descending.
        """
        exact: list[tuple[str, list[str]]] = []
        wildcard: list[tuple[str, list[str]]] = []

        resolution_base = base_url if base_url else config_dir

        for alias_pattern, candidates in paths.items():
            if not isinstance(candidates, list):
                continue
            abs_templates: list[str] = []
            for candidate in candidates:
                if not isinstance(candidate, str):
                    continue
                abs_templates.append(str((resolution_base / candidate).resolve()))
            if not abs_templates:
                continue

            if "*" in alias_pattern:
                wildcard.append((alias_pattern, abs_templates))
            else:
                exact.append((alias_pattern, abs_templates))

        # Most-specific wildcard first (longest prefix before *).
        wildcard.sort(key=lambda e: len(e[0].split("*")[0]), reverse=True)
        return exact + wildcard

    # ------------------------------------------------------------------
    # Per-file config lookup (walk-up with cache)
    # ------------------------------------------------------------------

    def _find_config_for_file(self, source_file: Path) -> ResolvedConfig | None:
        """Find the nearest tsconfig for a source file by walking up.

        When that config is a solution, the referenced project that owns the
        file applies instead; a file no project owns keeps the solution's.
        """
        directory = self._resolved_dir(source_file.parent)
        config = self._find_config_for_dir(directory)
        if config is None:
            return None
        projects = self._config_projects.get(config.config_path)
        if projects:
            path = (directory / source_file.name).as_posix()
            for project in projects:
                if project.owns(path):
                    return project.config
        return config

    def _find_config_for_dir(self, directory: Path) -> ResolvedConfig | None:
        """Find the nearest tsconfig for a source directory by walking up."""
        return self._nearest(directory, self._dir_to_config, self._file_config_cache)

    def _nearest(self, directory: Path, by_dir: dict[Path, Any], cache: dict[Path, Any]) -> Any:
        """The *by_dir* value of *directory* or its nearest ancestor in the repo, memoized."""
        if directory in cache:
            return cache[directory]

        current = directory
        while True:
            if current in by_dir:
                cache[directory] = by_dir[current]
                return by_dir[current]
            parent = current.parent
            if parent == current or not current.is_relative_to(self._repo_path):
                break
            current = parent

        cache[directory] = None
        return None

    # ------------------------------------------------------------------
    # Pattern matching helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _match_alias(alias_pattern: str, module_path: str) -> str | None:
        """Return captured wildcard text if *alias_pattern* matches, else ``None``.

        For exact patterns (no ``*``): returns ``""`` on match.
        For wildcard patterns: returns the text that ``*`` matched.
        """
        if "*" not in alias_pattern:
            return "" if module_path == alias_pattern else None
        prefix, suffix = alias_pattern.split("*", 1)
        if not module_path.startswith(prefix):
            return None
        remainder = module_path[len(prefix) :]
        if suffix and not remainder.endswith(suffix):
            return None
        if suffix:
            return remainder[: len(remainder) - len(suffix)]
        return remainder

    def _apply_template(self, template: str, captured: str) -> str | None:
        """Substitute *captured* into a candidate template and probe extensions."""
        concrete = template.replace("*", captured, 1) if "*" in template else template
        return self._try_extensions(Path(concrete))

    def _try_extensions(self, base: Path) -> str | None:
        """Try common TS/JS extensions and index files, return first ``path_set`` hit."""
        if "\x00" in str(base):
            # No file path holds a NUL, and the OS rejects one in a lookup.
            return None
        # 1. As-is (if template already has extension).
        parent, name = base.parent, base.name
        rel = self._probe(parent, name)
        if rel is not None:
            return rel

        # 2. Direct extensions, appended to the name as a string:
        # ``Path.with_suffix`` would replace ``.config`` in ``app/layout.config``
        # and probe the wrong file.
        for ext in _TS_EXTENSIONS:
            rel = self._probe(parent, name + ext)
            if rel is not None:
                return rel

        # 3. Index files (base is a directory).
        for index in _INDEX_FILES:
            rel = self._probe(base, index)
            if rel is not None:
                return rel

        # 4. The source file an emitted extension names (``store.js``).
        for source in source_names_of_written(name):
            rel = self._probe(parent, source)
            if rel is not None:
                return rel

        return None

    def _probe(self, directory: Path, name: str) -> str | None:
        """Return the ``path_set`` entry ``(directory / name).resolve()`` lands on, or ``None``.

        Answers from memory: the directory is resolved once and listed once,
        and a plain entry resolves to ``<real dir>/<name>``. Whenever the OS
        could resolve the name differently (a link or reparse point, a case-only
        variant on a case-insensitive filesystem, a name Windows rewrites, a
        long path), it falls back to the real ``Path.resolve()``.
        """
        real_dir = self._resolved_dir(directory)
        entries = None if _needs_os_resolve(name, real_dir) else self._listing(real_dir)
        if entries is None:
            return self._probe_slow(directory / name)
        exact, folded = entries
        is_link = exact.get(name)
        if is_link or (is_link is None and _fold(name) in folded):
            return self._probe_slow(directory / name)
        prefix = self._repo_prefix(real_dir)
        if prefix is None:
            return None
        rel = f"{prefix}/{name}" if prefix else name
        return rel if rel in self._path_set else None

    def _probe_slow(self, path: Path) -> str | None:
        try:
            rel = path.resolve().relative_to(self._repo_path).as_posix()
        except ValueError:
            return None
        return rel if rel in self._path_set else None

    def _resolved_dir(self, directory: Path) -> Path:
        """``directory.resolve()``, memoized for the life of this resolver."""
        key = str(directory)
        real = self._real_dirs.get(key)
        if real is None:
            real = self._real_dirs[key] = directory.resolve()
        return real

    def _listing(self, real_dir: Path) -> tuple[dict[str, bool], frozenset[str]] | None:
        """``{name: is_link_or_reparse_point}`` and casefolded names for *real_dir*.

        A missing directory (or a file) lists as empty, which matches how a
        non-strict resolve leaves the name as written. ``None`` means the
        directory could not be read, so the caller asks the OS.
        """
        key = str(real_dir)
        if key in self._listings:
            return self._listings[key]
        listing: tuple[dict[str, bool], frozenset[str]] | None
        try:
            with os.scandir(real_dir) as it:
                exact = {entry.name: _is_link_entry(entry) for entry in it}
            listing = (exact, frozenset(_fold(n) for n in exact))
        except (FileNotFoundError, NotADirectoryError):
            listing = ({}, frozenset())
        except OSError:
            listing = None
        self._listings[key] = listing
        return listing

    def _repo_prefix(self, real_dir: Path) -> str | None:
        """Repo-relative POSIX path of *real_dir* (``""`` at the root), or ``None`` outside."""
        key = str(real_dir)
        if key not in self._dir_prefixes:
            try:
                rel = real_dir.relative_to(self._repo_path).as_posix()
                self._dir_prefixes[key] = "" if rel == "." else rel
            except ValueError:
                self._dir_prefixes[key] = None
        return self._dir_prefixes[key]

    # ------------------------------------------------------------------
    # JSON parsing
    # ------------------------------------------------------------------

    def _read_config(self, config_path: Path) -> dict[str, Any] | None:
        """:meth:`_parse_json_lenient`, noting *config_path* in :attr:`read_paths`."""
        self.read_paths.add(config_path)
        if config_path not in self._parsed_configs:
            self._parsed_configs[config_path] = self._parse_json_lenient(config_path)
        return self._parsed_configs[config_path]

    @staticmethod
    def _parse_json_lenient(config_path: Path) -> dict[str, Any] | None:
        """Parse JSON with comment and trailing-comma tolerance (common in tsconfig)."""
        try:
            # ``tsc`` skips a BOM; ``json.loads`` refuses it.
            text = config_path.read_text(encoding="utf-8-sig", errors="ignore")
            try:
                data = json.loads(text)
            except json.JSONDecodeError:
                stripped = _strip_jsonc_comments(text)
                cleaned = re.sub(r",\s*([}\]])", r"\1", stripped)
                data = json.loads(cleaned)
            return data if isinstance(data, dict) else None
        except Exception as exc:
            log.warning("tsconfig_parse_failed", path=str(config_path), error=str(exc))
            return None


# Below Windows' MAX_PATH (260) with room to spare: a longer path can come back
# from ``resolve()`` with a ``\\?\`` prefix, so let the OS answer it.
_MAX_IN_MEMORY_PATH = 240


#: Packages whose framework declares ``@/`` itself (Nuxt's source dir, SvelteKit's ``kit.alias``).
_FRAMEWORK_CONFIG_PREFIXES = ("nuxt.config.", "svelte.config.")


def _plain_subpath(path: str) -> bool:
    """Is *path* a plain relative path, with no empty, ``.`` or ``..`` part and no drive or backslash?"""
    return "\\" not in path and ":" not in path and all(
        part not in ("", ".", "..") for part in path.split("/")
    )


def _needs_os_resolve(name: str, real_dir: Path) -> bool:
    """Whether only the OS can say where ``real_dir / name`` resolves to.

    ``..``/``.`` and an empty name are not plain entries. Windows strips a
    trailing dot or space, expands an 8.3 short name (``~``) and reads ``:`` as
    a stream, so those names may resolve to an entry spelled differently.
    A custom short name set with ``fsutil`` carries no ``~`` and is not caught.
    """
    return (
        not name
        or name[-1] in ". "
        or "~" in name
        or ":" in name
        or len(str(real_dir)) + len(name) >= _MAX_IN_MEMORY_PATH
    )


def _fold(name: str) -> str:
    """Key under which a case- or normalization-insensitive filesystem may match *name*."""
    return unicodedata.normalize("NFD", name).casefold()


def _is_link_entry(entry: os.DirEntry[str]) -> bool:
    """True when resolving *entry* may land somewhere else: a symlink or reparse point."""
    try:
        return entry.is_symlink() or _is_reparse_point(entry)
    except OSError:
        return True


def _glob_regex(patterns: list[str], *, subtree: bool) -> re.Pattern[str] | None:
    """Compile tsconfig ``include``/``exclude`` globs over absolute POSIX paths.

    ``*`` and ``?`` stay within one path segment and ``**/`` spans any number
    of directories. An ``include`` entry whose last segment has no extension
    or wildcard names a directory, so it covers everything below it; with
    *subtree* (``exclude``) every pattern also covers what lies below a match.
    """
    alternatives: list[str] = []
    for pattern in patterns:
        segments = pattern.split("/")
        last = segments[-1]
        if last == "**":
            segments.append("*")
        elif not subtree and "." not in last and "*" not in last and "?" not in last:
            segments += ["**", "*"]
        regex = ""
        for i, segment in enumerate(segments):
            if segment == "**":
                regex += "(?:[^/]+/)*"
                continue
            regex += "".join(
                "[^/]*" if c == "*" else "[^/]" if c == "?" else re.escape(c) for c in segment
            )
            if i < len(segments) - 1:
                regex += "/"
        if subtree:
            regex += "(?:/.*)?"
        alternatives.append(f"(?:{regex})")
    return re.compile("|".join(alternatives)) if alternatives else None


def _strip_jsonc_comments(text: str) -> str:
    """Strip // and /* */ comments from JSONC text while preserving string literals."""
    out: list[str] = []
    i = 0
    n = len(text)
    in_string = False

    while i < n:
        c = text[i]
        if in_string:
            out.append(c)
            if c == "\\":
                if i + 1 < n:
                    i += 1
                    out.append(text[i])
            elif c == '"':
                in_string = False
            i += 1
        else:
            if c == '"':
                in_string = True
                out.append(c)
                i += 1
            elif c == "/" and i + 1 < n and text[i + 1] == "/":
                i += 2
                while i < n and text[i] != "\n":
                    i += 1
            elif c == "/" and i + 1 < n and text[i + 1] == "*":
                i += 2
                while i + 1 < n and not (text[i] == "*" and text[i + 1] == "/"):
                    i += 1
                i += 2
            else:
                out.append(c)
                i += 1
    return "".join(out)


def wire_tsconfig_resolver(
    graph_builder: Any,
    repo_path: str | Path,
    *,
    include_submodules: bool = False,
    include_nested_repos: bool = False,
) -> None:
    """Wire up the TsconfigResolver for the given GraphBuilder, if TS/JS files are present.

    Needs to be called after add_file() but before build().
    """
    # We duck-type graph_builder to avoid circular imports. It has ._parsed_files.
    parsed_files = graph_builder._parsed_files.values()
    # Svelte counts: a SvelteKit app's aliases live in its tsconfig, and a
    # .svelte component's imports go through the same TS/JS resolver.
    if not any(pf.file_info.language in TS_JS_LANGUAGES for pf in parsed_files):
        return

    try:
        _path_set = set(graph_builder._parsed_files.keys())
        _resolver = TsconfigResolver(
            repo_path=Path(repo_path),
            path_set=_path_set,
            prune_nested_git=not (include_submodules or include_nested_repos),
        )
        graph_builder.set_tsconfig_resolver(_resolver)
    except Exception as _resolver_exc:
        log.warning("tsconfig_resolver_init_failed", error=str(_resolver_exc))
