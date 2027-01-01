"""Which non-source files the graph build reads, and whether an edit changed what it read.

A graph patch is exact only when every input of the build that it does not
re-derive is unchanged. Source files are compared through their parses
(:mod:`.surface`); this module covers the rest of a commit: manifests,
configs, lockfiles, assets and data files.

- A file no build step opens or looks for cannot change the graph. Lockfiles,
  images and CI workflow files are of this kind. A file the build only looks
  for (``requirements.txt``) changes it when added or removed, not when edited.
  Adding or removing any other file moves at most the imports that resolve to
  it, which a refreshing patch resolves again, unless that creates or deletes
  a directory some resolver decides from (:data:`_FOLDER_LANGUAGES`).
  :func:`presence_read` names the files some step opens or looks for, by name,
  glob or directory, from the readers under ``ingestion/`` (resolvers,
  warmups, framework edges, dynamic hints) plus the traverser, the tech stack
  detector and the manifest names the language registry declares. The list
  is deliberately wide: a file it names wrongly only costs a full build.
  A file the walk does not index, edited in place, is narrower still: the
  readers that see only indexed files (the API-contract flag) never open it,
  and neither does any step for prose, data and the source languages of
  :data:`_UNWALKED_LANGUAGES` when no name or ``tsconfig`` leads to it.
- ``.gitignore`` decides which files the walk indexes and which build
  outputs ``package.json`` names count as checked in (``git check-ignore``).
  An edit that leaves both as the last build had them cannot change the graph.
  ``.repowiseIgnore`` decides only the first.
- A manifest the build does read can still be edited in a way no reader sees,
  such as a version bump. For ``package.json``, ``pyproject.toml``,
  ``go.mod`` and ``CMakeLists.txt`` the last build records a digest of what
  its readers can consume
  (:func:`record_inputs`), and an edit that leaves the digest, the dependencies
  between workspace members and the detected tech stack unchanged leaves the
  graph unchanged. A Gradle script in Kotlin
  is indexed source, so its digest (source sets, the modules and builds it
  names) only ever refuses a patch. So is a ``Package.swift`` (targets, packages
  it takes in by path).

The names listed here are a first guess. What decides is the record of the files
the last build opened or tried to open (:mod:`repowise.core.ingestion.build_reads`):
a file in it always counts as read, under any name, so a reader nobody listed
costs a full build, not a stale edge. Ceiling: a step that only asks whether a
path exists leaves no record and must be named here.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import tomllib
from collections.abc import Callable, Collection, Iterable, Mapping
from functools import cache
from pathlib import Path, PurePosixPath
from typing import Any

from repowise.core.ingestion.framework_facts.astro import ASTRO_CONFIGS, directory_in
from repowise.core.ingestion.framework_facts.nuxt import NUXT_CONFIGS, nuxt_config_reads

# Files a graph step opens by exact name (lowercased), wherever they sit, on
# top of every manifest and descriptor name the language registry declares
# (:func:`_registry_names`), which this list does not restate.
_READ_NAMES = frozenset(
    name.lower()
    for name in (
        # traversal: ignore rules, submodules, console scripts, test roots.
        # ``.gitattributes`` is not here: no graph step opens it.
        ".gitignore", ".gitmodules", ".repowiseignore",
        "pytest.toml", ".pytest.toml", "pytest.ini", ".pytest.ini", "tox.ini",
        "phpunit.xml", "phpunit.dist.xml", "phpunit.xml.dist", "ProjectVersion.txt",
        # JS / TS workspaces, entries, aliases, tool configs
        "plugin.json", "jsconfig.json", "pnpm-workspace.yaml",
        "angular.json", "project.json", "deno.json", "deno.jsonc",
        # other ecosystems' workspace and build files no spec declares
        "go.work", "build.sc", "settings.gradle", "settings.gradle.kts",
        "PublicAPI.Shipped.txt", "compile_commands.json",
        # build scripts naming the C/C++ sources they compile
        "SConscript", "SConstruct", "setup.py",
        # Xcode project naming a Swift target's bridging header
        "project.pbxproj",
        "AndroidManifest.xml", "web.xml", "spring.factories",
        "cumulusci.yml", "dbt_project.yml",
        ".luaurc", "plugin.cfg",
        "serverless.yml", "serverless.yaml", "template.yml", "template.yaml",
        "Dockerfile", "docker-compose.yml", "docker-compose.yaml",
        # docs-site markers that change sibling files' code origin
        "mkdocs.yml", "mkdocs.yaml", "_config.yml", "book.toml", "antora.yml",
        "docfx.json", "writerside.cfg",
    )
)

# Globs over the lowercased file name.
_READ_GLOBS = (
    "tsconfig*.json", "vitest.config.*", "vite.config.*", "jest.config.*",
    "playwright.config.*", "*.mdx",
    "*.vbproj", "*.fsproj", "*.sln", "*.props", "*.targets",
    "*.gemspec", "phpstan*.neon", "phpstan*.neon.dist", "*.tf",
    # what the C headers of a repo are called in Swift, and the header a target names
    "*.modulemap", "*.xcconfig",
    "*.uid", "*.pro", "*.vcxproj", "*.rc", "*.cmake", "*.bzl", "*.build.cs",
    "*.dproj", "*.lpi", "*.dpr", "*.dpk", "*.lpr", "*.lpk",
    # response files a compile_commands.json entry names with ``@``
    "*.rsp",
    "*.xml", "*.xaml", "*.axaml", "*.asax", "*.aspx", "*.ascx", "*.ashx", "*.asmx", "*.master",
    "*.imports", "*.properties", "*.flexipage", "*.quickaction", "*.tab",
)

# API specs, read whole to flag the file itself as an API contract. Only the
# traverser reads them, and only a file it indexes, so they are no input of a
# build that does not index them.
_INDEXED_READ_GLOBS = ("*openapi*", "*swagger*", "api.json", "api.yaml", "api.yml")

# Directory segments under which steps read files by directory, not by name.
_READ_DIR_SEGMENTS = frozenset(
    {"meta-inf", "web-inf", ".cmake", ".repowise", "res", "resources",
     "flexipages", "quickactions", "tabs", "experiences"}
)
# Of those, the ones whose readers open only files of a known language
# (Android ``res/**/*.xml``, ``src/main/resources/*.yml`` and the like, Laravel
# views), so an unknown-language file under them (``Localizable.xcstrings``)
# is not opened.
_LANGUAGE_READ_DIR_SEGMENTS = frozenset({"res", "resources"})

# Files under ``.repowise/`` the engine writes and no graph step opens. The
# rest of the directory stays read: ``config.yaml`` sets the SQL dialect and
# the exclude patterns.
_UNREAD_REPOWISE_NAMES = frozenset({"decisions.yaml"})

# Languages whose unindexed files no graph step opens by extension or by
# walking a directory: steps open them only by name (manifests, configs), under
# the directories above or through a ``tsconfig``, so an edit in place to any
# other is seen by nothing.
# The other source languages stay out: resolvers walk the disk for ``.cs``,
# ``.java``, ``.kt`` and ``.rb`` files. ``.mdx`` is matched by glob first (the
# TypeScript warmup reads it). ``test_no_step_opens_unindexed_source`` watches
# the reads of a full build for the source languages here.
_UNWALKED_LANGUAGES = frozenset(
    {"markdown", "asciidoc", "json", "yaml", "toml"}
    | {"typescript", "javascript", "go", "graphql", "proto", "html", "sql"}
)

# Languages whose files may be data no step reads: an edit to one is then
# inert like prose, provided its parse is empty and it is not read by name.
DATA_LANGUAGES = frozenset({"json", "yaml", "toml"})

# Indexed files whose text no resolver reads but which a step may take as its
# config, whatever they are called.
_CONFIG_LIKE_LANGUAGES = DATA_LANGUAGES | {"html", "sql"}

# Languages whose resolvers decide from which directories exist: Rails autoload
# roots, JVM source sets, Swift targets.
_FOLDER_LANGUAGES = frozenset({"ruby", "java", "kotlin", "scala", "swift"})


@cache
def _registry_names() -> frozenset[str]:
    """Every manifest or descriptor name a language spec declares, and every
    framework config ``framework_facts`` reads beside a ``package.json``, lowercased."""
    from repowise.core.ingestion.framework_facts import JS_FRAMEWORKS
    from repowise.core.ingestion.languages.registry import REGISTRY

    names = REGISTRY.manifest_filenames() | REGISTRY.descriptor_filenames()
    configs = {name for facts in JS_FRAMEWORKS for name in facts.config_files}
    return frozenset(name.lower() for name in names | configs)


@cache
def _read_globs() -> tuple[str, ...]:
    """:data:`_READ_GLOBS` plus the registry's package-manifest globs, lowercased."""
    from repowise.core.ingestion.languages.registry import REGISTRY

    return (*_READ_GLOBS, *sorted(g.lower() for g in REGISTRY.package_manifest_globs()))


def _read_by_name(name: str) -> bool:
    """Whether a step opens files of this (lowercased) name wherever they sit."""
    if name in _READ_NAMES or name in _registry_names():
        return True
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in _read_globs())


def _read_dirs(pure: PurePosixPath) -> set[str]:
    """The directory segments of lowercased *pure* under which a step reads it."""
    dirs = set(_READ_DIR_SEGMENTS.intersection(pure.parts[:-1]))
    if pure.parent.name == ".repowise" and pure.name in _UNREAD_REPOWISE_NAMES:
        dirs.discard(".repowise")
    return dirs


def presence_read(path: str) -> bool:
    """Whether some graph step opens *path* or checks that it exists."""
    pure = PurePosixPath(path.lower())
    if _read_by_name(pure.name) or _read_dirs(pure):
        return True
    if any(fnmatch.fnmatchcase(pure.name, pattern) for pattern in _INDEXED_READ_GLOBS):
        return True
    from repowise.core.ingestion.framework_edges.test_runner_setup import is_runner_config

    return is_runner_config(path)


def _opened_unindexed(path: str, language: str | None) -> bool:
    """Whether some graph step opens *path* though the walk does not index it.

    :func:`presence_read` without the readers that see only indexed files.
    """
    pure = PurePosixPath(path.lower())
    if _read_by_name(pure.name):
        return True
    dirs = _read_dirs(pure)
    if language in (None, "unknown"):
        dirs -= _LANGUAGE_READ_DIR_SEGMENTS
    if dirs:
        return True
    from repowise.core.ingestion.framework_edges.test_runner_setup import is_runner_config

    return is_runner_config(path)


# --- what the build reads from the manifests it does open --------------------

# Top-level package.json fields no graph step reads. The dependency fields'
# versions feed only the tech stack, which is compared on its own; the names a
# step looks for (which JS framework loads files by convention) are kept, as is
# Nuxt's version, which says whether its default source directory is app/.
_NPM_UNREAD = frozenset(
    {
        "version", "description", "keywords", "author", "contributors", "maintainers",
        "license", "repository", "homepage", "bugs", "funding", "private",
        "publishConfig", "files", "packageManager", "dependencies", "devDependencies",
        "peerDependencies", "peerDependenciesMeta", "optionalDependencies",
        "bundledDependencies", "bundleDependencies", "overrides", "resolutions",
        "volta", "lint-staged", "prettier", "eslintConfig", "browserslist",
    }
)
# pyproject.toml tables and fields no graph step reads (the tech stack scans
# the root file's text, and is compared on its own).
_PYPROJECT_UNREAD_TOP = frozenset({"build-system", "dependency-groups"})
_PYPROJECT_UNREAD_PROJECT = frozenset(
    {
        "version", "description", "readme", "requires-python", "license", "license-files",
        "authors", "maintainers", "keywords", "classifiers", "urls", "dependencies",
        "optional-dependencies", "dynamic",
    }
)
_PYPROJECT_UNREAD_TOOLS = frozenset(
    {
        "ruff", "mypy", "coverage", "black", "isort", "pyright", "codespell", "pylint",
        "bumpversion", "towncrier", "hatch", "setuptools_scm", "flit",
        "commitizen", "check-manifest", "interrogate", "pydocstyle", "bandit", "cibuildwheel",
    }
)


def _package_json(text: str, path: Path, _root: Path) -> object:
    from repowise.core.config_text import load_json
    from repowise.core.ingestion.framework_edges.test_runner_setup import (
        leaves_its_directory,
        setup_specs,
    )
    from repowise.core.ingestion.framework_facts import (
        NPM_DEP_FIELDS,
        NPM_READ_PACKAGES,
        NUXT,
        parse_npm_manifest,
    )

    # The build's own reader: it skips a manifest nested too deep.
    data = load_json(text, path)
    manifest = parse_npm_manifest(data)
    versions = manifest.versions if manifest else {}
    read_versions = {p: versions[p] for p in NUXT.npm_packages if p in versions}
    # By field: the React Router reader looks in two of them only.
    read_names: dict[str, list[str]] = {}
    if isinstance(data, dict):
        for field in NPM_DEP_FIELDS:
            block = data.get(field)
            read_names[field] = sorted(NPM_READ_PACKAGES.intersection(block if isinstance(block, dict) else ()))
        data = {k: v for k, v in data.items() if k not in _NPM_UNREAD}
    # The test-runner handler scans the raw text, at any depth.
    raw = text.encode()
    return [data, setup_specs(raw), leaves_its_directory(raw), read_names, read_versions]


def _without(table: object, unread: frozenset[str]) -> object:
    if isinstance(table, dict):
        return {k: v for k, v in table.items() if k not in unread}
    return table


def _pyproject(text: str, _path: Path, _root: Path) -> object:
    data = tomllib.loads(text)
    out = {k: v for k, v in data.items() if k not in _PYPROJECT_UNREAD_TOP}
    if "project" in out:
        out["project"] = _without(out["project"], _PYPROJECT_UNREAD_PROJECT)
    if "tool" in out:
        out["tool"] = _without(out["tool"], _PYPROJECT_UNREAD_TOOLS)
        # Of setuptools' table, the C/C++ warmup reads only the extensions.
        if isinstance(out["tool"], dict) and isinstance(out["tool"].get("setuptools"), dict):
            out["tool"]["setuptools"] = out["tool"]["setuptools"].get("ext-modules")
    return out


def _go_mod(_text: str, path: Path, root: Path) -> object:
    # The Go resolver's own readers: whatever they return is all it uses.
    from repowise.core.ingestion.resolvers.go import (
        _read_local_replacements,
        _read_module_directive,
    )

    return [_read_module_directive(path), _read_local_replacements(path, root)]


def _cmake_lists(_text: str, path: Path, root: Path) -> object:
    # The C/C++ workspace index reads a CMakeLists.txt only through this
    # parse (targets, sources, include dirs, defines, subdirectories), and
    # combines the parses of every file the reactor reaches: equal parses,
    # equal index. Comments, messages and commands it skips drop out.
    from dataclasses import asdict

    from repowise.core.ingestion.external_systems.cmake import parse_cmake_lists

    return json.dumps(asdict(parse_cmake_lists(path, repo_root=root)), sort_keys=True)


_PROJECTORS: dict[str, Callable[[str, Path, Path], object]] = {
    "package.json": _package_json,
    "pyproject.toml": _pyproject,
    "go.mod": _go_mod,
    "CMakeLists.txt": _cmake_lists,
}


def _gradle_script(_text: str, path: Path, _root: Path) -> object:
    from repowise.core.ingestion.resolvers.jvm_gradle import build_script_facts

    return build_script_facts(path)


def _gradle_settings(text: str, _path: Path, _root: Path) -> object:
    from repowise.core.ingestion.resolvers.jvm_gradle import strip_gradle_comments

    return strip_gradle_comments(text).split()


def _swift_package(_text: str, path: Path, _root: Path) -> object:
    from repowise.core.ingestion.resolvers.swift_spm import (
        parse_package_manifest,
        parse_package_swift,
    )

    return [parse_package_swift(path), parse_package_manifest(path)]


def _astro_config(text: str, _path: Path, _root: Path) -> object:
    return [directory_in(text, "publicDir", "public"), directory_in(text, "srcDir", "src")]


def _nuxt_config(text: str, _path: Path, _root: Path) -> object:
    return nuxt_config_reads(text)


# Indexed source that a build step also reads as a manifest. Its parse decides what an
# edit does to its own edges, and the record whether other files' may move.
_SOURCE_PROJECTORS: dict[str, Callable[[str, Path, Path], object]] = {
    "build.gradle.kts": _gradle_script,
    "settings.gradle.kts": _gradle_settings,
    "Package.swift": _swift_package,
    **dict.fromkeys(ASTRO_CONFIGS, _astro_config),
    **dict.fromkeys(NUXT_CONFIGS, _nuxt_config),
}


def _is_recorded(path: str) -> bool:
    return PurePosixPath(path).name in _SOURCE_PROJECTORS or has_projection(path)


def has_projection(path: str) -> bool:
    """Whether an edit to *path* can be cleared by comparing what its readers read."""
    return PurePosixPath(path).name in _PROJECTORS


def _digest(root: Path, path: str) -> str | None:
    """Digest of what the build reads from *path*; ``None`` when it does not exist.

    A file its readers cannot decode or parse digests by its bytes, so any
    edit to it counts as a change.
    """
    file = root / path
    try:
        raw = file.read_bytes()
    except FileNotFoundError:
        return None
    except OSError:
        return "unreadable"
    try:
        text = raw.decode("utf-8")
        name = PurePosixPath(path).name
        view = (_PROJECTORS.get(name) or _SOURCE_PROJECTORS[name])(text, file, root)
        # Of two ``exports`` patterns that match alike, the resolver takes the first.
        blob = json.dumps(view, sort_keys=name != "package.json", default=str)
    except Exception:
        return "raw:" + hashlib.sha256(raw).hexdigest()
    return "view:" + hashlib.sha256(blob.encode()).hexdigest()


def _member_dependencies(root: Path) -> dict[str, list[str]]:
    """The workspace members each workspace member depends on, which the build units read.

    Which names are members is known only from all the files, so the digest of one
    ``package.json`` cannot hold them.
    """
    from repowise.core.ingestion.resolvers.ts_workspace import build_workspace_info

    members = build_workspace_info(root)
    return {name: sorted(info["dependencies"] & members.keys()) for name, info in members.items()}


def stack_names(root: Path) -> list[str]:
    """The tech stack names that pick the framework-edge handlers."""
    from repowise.core.ingestion.tech_stack import detect_tech_stack

    return sorted(item.name for item in detect_tech_stack(root))


def record_inputs(
    root: Path, paths: Iterable[str], *, prune_nested_git: bool = True
) -> dict[str, Any] | None:
    """What the build reads from its manifests, for the next patch to compare.

    ``builds`` are the build outputs ``package.json`` files name that count as
    checked in: on disk and not gitignored (``git check-ignore``). The
    TypeScript resolver reads a gitignored one as the source it was built
    from, so a ``.gitignore`` edit, or a local build, can move an import edge
    without changing any indexed file.

    Best effort: ``None`` (no record, so manifest edits fall back) on any error.
    """
    from repowise.core.ingestion.resolvers.ts_workspace.builds import recorded_checked_in_builds

    root = Path(root)
    try:
        files = {path: _digest(root, path) for path in sorted(set(paths)) if _is_recorded(path)}
        builds = recorded_checked_in_builds(root, prune_nested_git=prune_nested_git)
        members = _member_dependencies(root)
        return {"files": files, "members": members, "stack": stack_names(root), "builds": builds}
    except Exception:
        return None


def inputs_refusal(
    current: dict[str, Any] | None,
    record: dict[str, Any] | None,
    views: Collection[str],
    ignores: Collection[str] = (),
) -> str | None:
    """Why the manifests now differ from what the last build read, or ``None``.

    Every recorded manifest is compared, not just the changed ones: an edit
    the update's diff missed (uncommitted, or before its base) must not be
    taken as already seen. *ignores* are edited ``.gitignore`` files, which
    patch only against a record of the checked-in build outputs.
    """
    if current is None or record is None:
        needs = [*views, *ignores]
        if needs:
            return f"{min(needs)}: no record of what the last build read from it"
        # Checked-in builds can move with no diff (a local build), so they
        # are compared whenever either side holds some.
        if (record or {}).get("builds") or (current or {}).get("builds"):
            return "no record of which build outputs are checked in"
        return None
    before, now = record.get("files") or {}, current.get("files") or {}
    for path in sorted(set(before) | set(now)):
        if before.get(path, "absent") != now.get(path, "absent"):
            return f"{path}: a field the graph build reads changed"
    missing = sorted(set(views) - set(now))
    if missing:
        return f"{missing[0]}: no record of what the last build read from it"
    if record.get("members") != current.get("members"):
        return "a dependency between two workspace packages changed"
    if record.get("stack") != current.get("stack"):
        return "the detected tech stack changed"
    if "builds" not in record:
        # A record from before builds were recorded: unknown, so an edit that
        # can move them, or builds that count now, must refuse.
        if ignores or current.get("builds"):
            return "no record of which build outputs were checked in"
    elif record["builds"] != current.get("builds"):
        return "a build output a package.json names changed whether it is checked in"
    return None


# --- the gate ---------------------------------------------------------------

_LOCKFILE_NAMES = frozenset(
    {"package-lock.json", "yarn.lock", "pnpm-lock.yaml", "go.sum", "cargo.lock", "poetry.lock", "uv.lock"}
)
# Package manifests the graph build only looks for: the package-root scan and
# the build-unit fallback check that they exist, and no graph step opens them
# (their dependencies feed the external-systems refresh, which runs on its own).
# Adding or removing one is refused as a presence change; an edit in place is not.
_PRESENCE_ONLY_GLOBS = ("requirements*.txt",)


def _unread_unindexed(path: str) -> bool:
    """Whether an unindexed file, edited in place, is one no graph step reads.

    Live walks read unindexed files of some source extensions (an oversized
    ``.cs``, a gitignored ``.rb``), so only files the language registry cannot
    name, languages no step opens by extension
    (:data:`_UNWALKED_LANGUAGES`), Python, lockfiles, and manifests the build only
    looks for, qualify. The update has checked that the walk indexes the file
    neither now nor before, so readers of indexed files never see it.
    """
    from repowise.core.ingestion.languages.registry import REGISTRY

    pure = PurePosixPath(path)
    name = pure.name.lower()
    if any(fnmatch.fnmatchcase(name, pattern) for pattern in _PRESENCE_ONLY_GLOBS):
        return True
    language = REGISTRY.from_filename(pure.name) or REGISTRY.from_extension(pure.suffix.lower())
    if _opened_unindexed(path, language):
        return False
    if name in _LOCKFILE_NAMES or name.endswith(".lock"):
        return True
    # Python only when edited in place: one that comes or goes may make a package.
    return language in (None, "unknown", "python") or language in _UNWALKED_LANGUAGES


def _looked_for(path: str) -> bool:
    """Whether a step looks for *path* by name, glob or directory.

    :func:`presence_read`, plus the lockfiles and package manifests the build
    only looks for.
    """
    name = PurePosixPath(path).name.lower()
    return (
        presence_read(path)
        or name in _LOCKFILE_NAMES
        or name.endswith(".lock")
        or any(fnmatch.fnmatchcase(name, pattern) for pattern in _PRESENCE_ONLY_GLOBS)
    )


def _presence_inert(path: str) -> bool:
    """Whether adding or removing this unindexed file moves only what a refreshing patch redoes.

    Nothing looks for it (:func:`_looked_for`), and no step walks the disk for
    its language. A path written in an import or a manifest is probed by the
    import resolvers, framework edges and dynamic hints, all run again on the
    live tree.
    """
    from repowise.core.ingestion.languages.registry import REGISTRY

    if _looked_for(path):
        return False
    pure = PurePosixPath(path)
    language = REGISTRY.from_filename(pure.name) or REGISTRY.from_extension(pure.suffix.lower())
    return language in (None, "unknown") or language in _UNWALKED_LANGUAGES


def _keeps_its_directory(root: Path, path: str, presence_changed: Collection[str]) -> bool:
    """Whether *path*'s directory existed before the change and still exists.

    Asked where a resolver decides from which directories exist
    (:data:`_FOLDER_LANGUAGES`). A removed
    file's directory must still be on disk; an added file's must hold
    something the change did not add, or have lost a file it removed.
    Ceiling: an untracked entry in the directory counts as having been there
    before; a clean checkout (hosted) has none. So does a file the same
    change added under an exclude pattern, since the update drops excluded
    paths from the diff (#5944); an excluded file a step reads is already
    unseen by every patch. Upgrade path: pass the unfiltered diff here.
    """
    parent = PurePosixPath(path).parent.as_posix()
    if parent == ".":
        return True
    directory = root / parent
    if not (root / path).exists():
        return directory.is_dir()
    prefix = parent + "/"
    inside = [p for p in presence_changed if p.startswith(prefix)]
    if any(not (root / p).exists() for p in inside):
        return True
    try:
        names = os.listdir(directory)
    except OSError:
        return False
    for entry in names:
        rel = prefix + entry
        if rel not in presence_changed and not any(p.startswith(rel + "/") for p in inside):
            return True
    return False


def _unindexed_refusal(
    unparsed: Collection[str],
    presence_changed: Collection[str] | None,
    views: list[str],
    index_moved: bool,
    ignores: list[str],
    root: Path | None = None,
    config_reads: Collection[str] = (),
    folders_decide: bool = True,
) -> str | None:
    """Why an unindexed change could reach the graph; manifests go to *views*.

    A ``.gitignore`` decides two things the graph reads: which files the walk
    indexes, and which build outputs ``package.json`` names count as checked
    in. An edit to one goes to *ignores* when the indexed set is what the last
    build indexed (*index_moved* false); :func:`inputs_refusal` then compares
    the checked-in builds with the record. A ``.repowiseIgnore`` decides only
    the first, so it clears on the indexed set alone.

    A file edited in place clears when no step reads it
    (:func:`_unread_unindexed`) and the last build did not (*config_reads*). An
    added or removed one clears when it is :func:`_presence_inert`, the last
    build did not try to open it, and, where *folders_decide*, it keeps its
    directory; that needs the checkout at *root*.
    """
    for path in sorted(unparsed):
        if has_projection(path):
            views.append(path)
        elif presence_changed is None:
            return f"{path}: an unindexed file was added or removed"
        elif path in presence_changed:
            if (
                root is None
                or path in config_reads
                or not _presence_inert(path)
                or (folders_decide and not _keeps_its_directory(root, path, presence_changed))
            ):
                return f"{path}: an unindexed file was added or removed"
        elif (name := PurePosixPath(path).name.lower()) in (".gitignore", ".repowiseignore"):
            # Cleared by the indexed set here (index_moved) and, for a
            # .gitignore, which ``git check-ignore`` also reads, the recorded
            # checked-in builds (record_inputs, inputs_refusal).
            if index_moved:
                return f"{path}: it changed which files the walk indexes"
            if name == ".gitignore":
                ignores.append(path)
        elif path in config_reads or not _unread_unindexed(path):
            return f"{path}: the graph build reads this file"
    return None


def _cleared_edits(
    changed: dict[str, Any],
    previous_parse: Callable[[str, Any], Any],
    config_reads: Collection[str],
    views: list[str],
) -> set[str]:
    """Indexed data files whose edit no step can see; manifests also go to *views*."""
    from .surface import parse_is_empty

    cleared: set[str] = set()
    for path, parsed in changed.items():
        if parsed.file_info.language not in DATA_LANGUAGES or not parse_is_empty(parsed):
            continue
        before = previous_parse(path, parsed)
        if before is None or not parse_is_empty(before):
            continue
        if has_projection(path):
            views.append(path)
            cleared.add(path)
        elif not presence_read(path) and path not in config_reads:
            cleared.add(path)
    return cleared


def config_like_refusal(
    languages: Mapping[str, str],
    moved: Collection[str],
    config_reads: Collection[str],
    presence_changed: Collection[str] | None,
    root: Path,
    folders_decide: bool,
) -> str | None:
    """Why a page, query or data file may be another step's input, or ``None``.

    *languages* are the changed, added and removed indexed files. A page or a
    query patches as its own parse, and an added or removed data file as its
    path alone, so a step that takes the file as its config would keep a stale
    view: a ``tsconfig`` ``extends`` naming it (*config_reads*, the files the
    last build opened or tried to), a file a step finds by name or directory
    (``META-INF/services``). An edit to a data file is judged by
    :func:`_cleared_edits`. *moved* are the added and removed paths.
    """
    for path, language in sorted(languages.items()):
        if not is_config_like(language):
            continue
        if path not in moved and language in DATA_LANGUAGES:
            continue
        if path in config_reads or (_looked_for(path) if path in moved else presence_read(path)):
            return f"{path}: a graph step reads this {language} file as config"
        if (
            path in moved
            and folders_decide
            and not _keeps_its_directory(root, path, presence_changed or moved)
        ):
            return f"{path}: a resolver may look for its folder"
    return None


def is_config_like(language: str) -> bool:
    """Whether a step may take an indexed file of *language* as its config."""
    return language in _CONFIG_LIKE_LANGUAGES


def decides_from_folders(languages: Iterable[str]) -> bool:
    """Whether a repository of these languages has a resolver that looks at directories."""
    return not _FOLDER_LANGUAGES.isdisjoint(languages)


def plan_non_source_changes(
    *,
    unparsed: Collection[str],
    changed: dict[str, Any],
    previous_parse: Callable[[str, Any], Any],
    presence_changed: Collection[str] | None,
    config_reads: Collection[str],
    current: dict[str, Any] | None,
    record: dict[str, Any] | None,
    index_moved: bool = True,
    root: Path | None = None,
    folders_decide: bool = True,
) -> tuple[str | None, frozenset[str]]:
    """``(refusal, cleared)`` for the non-source part of an update.

    *unparsed* are changed paths the walk does not index now and did not
    before. Each must be a file no graph step opens, edited in place (not in
    *presence_changed*, the added, deleted and renamed paths; ``None`` when
    unknown), a file no step looks for, added or removed (where *folders_decide*,
    in a directory that stays in the checkout at *root*), or a manifest whose recorded
    view is unchanged. A ``.gitignore``
    qualifies when the walk indexes the files the last build did, give or
    take the paths in *presence_changed* (*index_moved* false), and the build
    outputs that count as checked in match the record.

    *cleared* are the indexed data and manifest files in *changed* whose edit
    no graph step can see: an empty parse before and after, and either no
    reader at all (not read by name, not in *config_reads*, the files the
    last build opened or tried to) or an unchanged recorded view.

    *current* and *record* are :func:`record_inputs` for this tree and for
    the last build; when both exist they must match whatever changed.
    """
    views: list[str] = []
    ignores: list[str] = []
    refusal = _unindexed_refusal(
        unparsed,
        presence_changed,
        views,
        index_moved,
        ignores,
        root,
        config_reads,
        folders_decide,
    )
    if refusal is not None:
        return refusal, frozenset()
    cleared = _cleared_edits(changed, previous_parse, config_reads, views)
    reason = inputs_refusal(current, record, views, ignores)
    return reason, (frozenset() if reason else frozenset(cleared))
