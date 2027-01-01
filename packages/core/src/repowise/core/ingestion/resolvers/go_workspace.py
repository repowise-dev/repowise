"""Go package index — groups ``.go`` files by their package directory.

Go's unit of compilation is the *package*: a directory of ``.go`` files
sharing a ``package X`` clause. Files in the same package reference each
other's symbols with **no import statement**, and a cross-package import
names a *package directory*, not a file. The legacy resolver
(``resolve_go_import``) returns only the first ``.go`` file it finds in an
imported package directory, so sibling files in that package get
``in_degree == 0`` and are mis-flagged as unreachable.

``GoPackageIndex`` models packages as first-class directories and maps an
import path → every ``.go`` file in the resolved package. It is the
foundation the call/type-ref/dead-code phases consume. Built once per
resolver run via :func:`get_or_build_go_index` and cached on the context,
mirroring the ``DotNetProjectIndex`` / ``CargoWorkspaceIndex`` pattern.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

import structlog

from ..source_text import source_text
from .go import read_go_modules

if TYPE_CHECKING:
    from .context import ResolverContext

log = structlog.get_logger(__name__)


@dataclass(frozen=True)
class GoPackage:
    """A single Go package — one directory of sibling ``.go`` files."""

    dir: str  # repo-relative POSIX path of the package directory ("" = repo root)
    pkg_name: str  # the ``package X`` clause (best-effort; "" if undetected)
    is_main: bool  # any file declares ``package main``
    files: tuple[str, ...]  # repo-relative POSIX ``.go`` paths, sorted
    build_constrained: bool = False  # any file carries //go:build or // +build
    has_init: bool = False  # any file declares a top-level ``func init``
    main_files: tuple[str, ...] = ()  # ``package main`` files declaring ``func main``
    # file -> (its ``package`` clause, its build-constraint lines); read by
    # ``languages.go_build_constraints`` to tell build variants apart.
    file_heads: dict[str, tuple[str, tuple[str, ...]]] = field(default_factory=dict)
    # name → defining file(s) within this package. Deferred to Phase 3
    # (call/type-ref resolution) — left empty here to keep the warmup pure
    # and dependency-light. See GO_PARITY_PLAN.md Phase 3.
    exported_symbols: dict[str, tuple[str, ...]] = field(default_factory=dict)


@dataclass
class GoPackageIndex:
    """Repo-scoped view of every local Go package."""

    packages: dict[str, GoPackage] = field(default_factory=dict)
    """Keyed by package directory (repo-relative POSIX)."""

    import_path_to_dir: dict[str, str] = field(default_factory=dict)
    """Maps a fully-qualified import path → its package directory."""

    modules: tuple[tuple[str, str], ...] = ()
    """``((module_dir, module_path), ...)`` the index was built from; empty
    when no ``go.mod`` was readable."""

    def files_for_import(self, import_path: str) -> tuple[str, ...]:
        """Return the *importable* ``.go`` files of the package the import names.

        ``_test.go`` files are excluded: they are compiled only into their own
        package's test binary and are never part of the surface an importer
        sees, so fanning an import out onto them asserts a dependency that
        cannot exist. Left in, they let unrelated packages' test files reach
        each other and close large false import cycles (issue #1294).

        ``GoPackage.files`` keeps the full list — sibling cohesion, dead-code
        rescue, and type-reference resolution all need test files to be part of
        their own package. Only the *import* surface is narrowed here.

        Empty tuple when the import path is not a local package (e.g. an
        external ``github.com/...`` dependency) — callers fall back to the
        external-node path for those.
        """
        pkg_dir = self.import_path_to_dir.get(import_path)
        if pkg_dir is None:
            return ()
        pkg = self.packages.get(pkg_dir)
        if not pkg:
            return ()
        return tuple(f for f in pkg.files if not f.endswith("_test.go"))

    def package_for_file(self, file_path: str) -> GoPackage | None:
        """Return the package owning *file_path*, or None."""
        if file_path.startswith("external:"):
            return None  # A marker like external:strings has no repository parent.
        parent = PurePosixPath(file_path).parent.as_posix()
        if parent == ".":
            parent = ""
        return self.packages.get(parent)


# A constraint directive: its keyword then a space or the line's end, so
# ``//go:builder`` is no directive. go/build trims the space after ``//``.
_BUILD_DIRECTIVE = re.compile(r"//(?:go:build|\s*\+build)(?:\s|$)")
_BLOCK_COMMENT = re.compile(r"/\*.*?\*/")


def _scan_go_file(text: str) -> tuple[str, bool, tuple[str, ...], bool, bool]:
    """Return ``(pkg_name, is_main, build_lines, has_init, has_main_func)``.

    *build_lines* are the file's ``//go:build`` / ``// +build`` lines; any
    makes the file build constrained.

    Reads only what's needed to characterise the file: the ``package``
    clause, whether a build constraint is present (must appear before the
    package clause, in the leading comment block), and whether a top-level
    ``func init()`` / ``func main()`` is declared. Cheap line scan — no
    tree-sitter.
    """
    lines = iter(text.removeprefix("﻿").splitlines())
    pkg_name, build_lines = _scan_go_header(lines)
    has_init = False
    has_main_func = False
    for raw in lines:
        line = raw.strip()
        # Top-level ``func init()`` — no receiver, exact name.
        if line.startswith("func init(") and "init()" in line.replace(" ", ""):
            has_init = True
        # Top-level ``func main()`` — the program entry when the file is
        # ``package main``. Filename is irrelevant to Go (cmd/task/task.go
        # is as much an entry as cmd/release/main.go).
        if line.startswith("func main(") and "main()" in line.replace(" ", ""):
            has_main_func = True
    return pkg_name, pkg_name == "main", tuple(build_lines), has_init, has_main_func


def go_build_lines(text: str) -> tuple[str, ...]:
    """The ``//go:build`` / ``// +build`` lines of a Go file."""
    return tuple(_scan_go_header(iter(text.removeprefix("\ufeff").splitlines()))[1])


def _scan_go_header(lines: Iterator[str]) -> tuple[str, tuple[str, ...]]:
    """Read *lines* up to the ``package`` clause: its name and the build-constraint lines.

    Text inside a block comment is no directive, and go/build trims the
    space after ``//``, so ``//  +build`` counts.
    """
    build_lines: list[str] = []
    in_block = False
    for raw in lines:
        line = raw.strip()
        if not line:
            continue
        if in_block or line.startswith("/*"):
            in_block = "*/" not in line[0 if in_block else 2 :]
            continue
        if _BUILD_DIRECTIVE.match(line):
            build_lines.append(line if line.startswith("//go:build") else "// " + line[2:].lstrip())
            continue
        words = _BLOCK_COMMENT.sub(" ", line).split()
        if not words:
            continue
        if words[0] == "package" and len(words) > 1:
            return words[1], tuple(build_lines)
    return "", tuple(build_lines)


def _read_text(ctx: ResolverContext, rel_path: str) -> str:
    if ctx.repo_path is None:
        return ""
    # ``getattr``: the call resolver builds this index from a stand-in
    # context with no source map (``call_language_strategies._Ctx``).
    source_map = getattr(ctx, "source_map", None)
    return source_text(rel_path, ctx.repo_path / rel_path, source_map) or ""


def _enclosing_module(
    pkg_dir: str, go_modules: tuple[tuple[str, str], ...]
) -> tuple[str, str, str] | None:
    """The module a package directory belongs to, as ``(module_dir, module_path, suffix)``.

    *go_modules* is ``((module_dir, module_path), ...)`` sorted longest
    module-path first; we re-rank by the longest matching *module_dir* so
    nested modules in a monorepo win over the root module. *suffix* is the
    package's path below the module root ("" for the root package).
    """
    best: tuple[str, str] | None = None
    best_len = -1
    for module_dir, mod_path in go_modules:
        if (
            module_dir == "" or pkg_dir == module_dir or pkg_dir.startswith(module_dir + "/")
        ) and len(module_dir) > best_len:
            best = (module_dir, mod_path)
            best_len = len(module_dir)
    if best is None:
        return None
    module_dir, mod_path = best
    suffix = pkg_dir[len(module_dir):].lstrip("/") if module_dir else pkg_dir
    return module_dir, mod_path, suffix


def _import_path_for_dir(
    pkg_dir: str, go_modules: tuple[tuple[str, str], ...]
) -> str | None:
    """Compute a package's import path from the enclosing module."""
    found = _enclosing_module(pkg_dir, go_modules)
    if found is None:
        return None
    _module_dir, mod_path, suffix = found
    return f"{mod_path}/{suffix}" if suffix else mod_path


def build_go_package_index(ctx: ResolverContext) -> GoPackageIndex:
    """Group every ``.go`` file in ``ctx.path_set`` by package directory.

    One walk over the path set; each file is read at most once to detect
    ``package main`` / build tags / ``func init``. The import-path → dir
    mapping reuses ``read_go_modules`` for monorepo correctness.
    """
    # Resolve the module list. Prefer the context's pre-read tuple; fall
    # back to a fresh read, then to the legacy single-module field so
    # manually-built test contexts still map import paths.
    go_modules = ctx.go_modules or read_go_modules(ctx.repo_path)
    # Only modules read from a real go.mod; ``exported_go_files`` keys off
    # ``index.modules`` and must export nothing without one.
    real_modules = tuple(go_modules)
    if not go_modules and ctx.go_module_path:
        go_modules = (("", ctx.go_module_path),)

    files_by_dir: dict[str, list[str]] = {}
    for path in ctx.sorted_paths:
        if not path.endswith((".go", ".templ")):
            continue
        parent = PurePosixPath(path).parent.as_posix()
        if parent == ".":
            parent = ""
        files_by_dir.setdefault(parent, []).append(path)

    index = GoPackageIndex(modules=real_modules)
    for pkg_dir, files in files_by_dir.items():
        files.sort()
        pkg_name = ""
        is_main = False
        build_constrained = False
        has_init = False
        main_files: list[str] = []
        heads: dict[str, tuple[str, tuple[str, ...]]] = {}
        for f in files:
            text = _read_text(ctx, f)
            name, file_main, file_bc, file_init, file_main_func = _scan_go_file(text)
            if text:
                # An unreadable file's constraint is unknown, not absent.
                heads[f] = (name, file_bc)
            # First non-empty package name wins (sibling files agree by
            # Go rule, except for the ``_test`` external-test package).
            if name and not pkg_name:
                pkg_name = name
            is_main = is_main or file_main
            build_constrained = build_constrained or bool(file_bc)
            has_init = has_init or file_init
            if file_main and file_main_func:
                main_files.append(f)
        index.packages[pkg_dir] = GoPackage(
            dir=pkg_dir,
            pkg_name=pkg_name,
            is_main=is_main,
            files=tuple(files),
            build_constrained=build_constrained,
            has_init=has_init,
            main_files=tuple(main_files),
            file_heads=heads,
        )
        import_path = _import_path_for_dir(pkg_dir, go_modules)
        if import_path is not None:
            index.import_path_to_dir[import_path] = pkg_dir

    log.debug(
        "Built Go package index",
        packages=len(index.packages),
        import_paths=len(index.import_path_to_dir),
        modules=len(go_modules),
    )
    return index


def exported_go_files(index: GoPackageIndex) -> list[str]:
    """Every non-test ``.go`` file a consumer outside the repo can import from.

    A package is importable from outside its module when it sits in a module
    the index knows, no segment of its path below the module root is
    ``internal``, and it is not ``package main``. Nothing is exported when no
    ``go.mod`` was readable. Whether a *symbol* in these files is exported is
    Go's capitalisation rule, already on ``Symbol.visibility``.
    """
    out: list[str] = []
    for pkg in index.packages.values():
        if pkg.is_main:
            continue
        found = _enclosing_module(pkg.dir, index.modules)
        if found is None:
            continue
        if "internal" in found[2].split("/"):
            continue
        out.extend(f for f in pkg.files if not f.endswith("_test.go"))
    return sorted(out)


def go_package_files(index: GoPackageIndex) -> dict[str, tuple[str, ...]]:
    """``{file: the non-test files of its package}``, for symbols declared across a package's files."""
    out: dict[str, tuple[str, ...]] = {}
    for pkg in index.packages.values():
        files = tuple(f for f in pkg.files if not f.endswith("_test.go"))
        for f in files:
            out[f] = files
    return out


_INDEX_KEY = "_go_package_index"


def cached_go_index(ctx: ResolverContext) -> GoPackageIndex | None:
    """The index :func:`get_or_build_go_index` cached on *ctx*, or None if none was built."""
    return getattr(ctx, _INDEX_KEY, None)


def get_or_build_go_index(ctx: ResolverContext) -> GoPackageIndex:
    """Return the cached GoPackageIndex, building it on first access."""
    cached = getattr(ctx, _INDEX_KEY, None)
    if cached is not None:
        return cached
    index = build_go_package_index(ctx)
    setattr(ctx, _INDEX_KEY, index)
    return index
