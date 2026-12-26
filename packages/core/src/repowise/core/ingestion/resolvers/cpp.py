"""C / C++ import resolution.

Resolves a ``#include "x/y.h"`` or ``#include <x/y.h>`` directive to a
repo-relative file path. Order, highest-fidelity first:

1. **compile_commands.json include dirs** for the *importer* TU.
2. **Stdlib filter** — angle-bracket system includes like ``<vector>``
   / ``<stdio.h>`` resolve to ``None`` (no edge emitted) so the graph
   isn't polluted with one external node per stdlib import.
3. **Workspace public-header map** (``CppWorkspaceIndex.public_header_includes``)
   so ``#include "leveldb/cache.h"`` lands on
   ``include/leveldb/cache.h`` even without ``compile_commands``.
4. **Per-target include-search-roots** for every target that owns the
   importer.
5. **Importer-directory relative** join (``db_impl.cc`` includes
   ``"db/builder.h"`` → ``db/builder.h``).
6. **Stem fallback** — last-ditch lookup against the global stem map; a
   path-qualified include only lands on a file whose path ends with it.

An include names one file, so it resolves to one file. Build-target
membership never becomes an import edge: an includer of one header does
not depend on every other file of that header's target. Dead-code
reachability reads target membership from stamps the C/C++ warmup puts
on file nodes instead.
"""

from __future__ import annotations

import posixpath
from pathlib import Path

from ...code_origin import path_origin
from ..languages.specs.cpp import INCLUDE_FRAGMENT_EXTENSIONS
from .context import ResolverContext

_SOURCE_TU_EXTS: tuple[str, ...] = (
    ".c",
    ".cc",
    ".cpp",
    ".cxx",
    ".c++",
    ".cppm",
    ".ixx",
    ".mxx",
    # Objective-C is a superset of C, so a ``.m`` / ``.mm`` file is a
    # translation unit for its plain-C symbols too.
    ".m",
    ".mm",
)
# Include fragments sit with the headers: ``#include "math_impl.inl"`` resolves
# by the same rules, and a fragment is never a translation unit of its own.
_HEADER_EXTS: tuple[str, ...] = (
    ".h",
    ".hpp",
    ".hxx",
    ".hh",
    ".h++",
    ".inc",
    *sorted(INCLUDE_FRAGMENT_EXTENSIONS),
)


def _is_system_include(module_path: str, system_form: bool) -> bool:
    """Best-effort check for a stdlib-style angle-bracket include."""
    if not system_form:
        return False
    from .cpp_workspace import is_stdlib_include

    return is_stdlib_include(module_path)


def _normalise_importer(importer_path: str, ctx: ResolverContext) -> tuple[str, str]:
    """Return ``(importer_repo_relative, importer_dir)``."""
    repo_root = ctx.repo_path.resolve() if ctx.repo_path else None
    importer_rel = importer_path
    if repo_root and Path(importer_path).is_absolute():
        try:
            importer_rel = Path(importer_path).resolve().relative_to(repo_root).as_posix()
        except ValueError:
            importer_rel = Path(importer_path).as_posix()
    importer_dir = posixpath.dirname(Path(importer_rel).as_posix())
    return importer_rel, importer_dir


def _resolve_single(
    module_path: str,
    importer_path: str,
    ctx: ResolverContext,
    *,
    system_form: bool,
) -> str | None:
    """Resolve a single include path; returns the resolved repo file or None."""
    repo_root = ctx.repo_path.resolve() if ctx.repo_path else None
    importer_rel, importer_dir = _normalise_importer(importer_path, ctx)

    # 1. compile_commands include dirs (absolute on-disk paths)
    for inc_dir in ctx.extract_include_dirs(importer_path):
        candidate = (Path(inc_dir) / module_path).resolve()
        if repo_root:
            try:
                rel = candidate.relative_to(repo_root).as_posix()
                if rel in ctx.path_set:
                    return rel
            except ValueError:
                pass

    # 2. Drop stdlib system includes outright — no node, no edge. The build's own
    # include dirs come first: a libc keeps its ``string.h`` there.
    if _is_system_include(module_path, system_form):
        return None

    # Lazy import to avoid pulling the workspace index on every C file
    # parse if it isn't relevant (the warmup builds it eagerly when any
    # C/C++ files are present).
    cpp_index = None
    try:
        from .cpp_workspace import get_or_build_cpp_index

        cpp_index = get_or_build_cpp_index(ctx)
    except Exception:
        cpp_index = None

    # 3. Workspace public-header map
    if cpp_index is not None:
        target = cpp_index.public_header_includes.get(module_path)
        if target and target in ctx.path_set:
            return target

    # 4. Per-target include-search-roots for the importer's owning targets
    if cpp_index is not None:
        owning = cpp_index.file_to_targets.get(importer_rel, ())
        for tid in owning:
            search_roots = cpp_index.target_include_search_dirs.get(tid, ())
            for root in search_roots:
                joined = posixpath.normpath(posixpath.join(root, module_path)) if root else module_path
                if joined in ctx.path_set:
                    return joined

    # 5. Importer-directory relative
    candidate_rel = posixpath.normpath(posixpath.join(importer_dir, module_path))
    # An adapter named after the header it wraps (``adapters/ae.h`` with ``<ae.h>``) is not it.
    if candidate_rel in ctx.path_set and candidate_rel != importer_rel:
        return candidate_rel

    # 6. Stem fallback
    return _stem_fallback(module_path, importer_rel, importer_dir, ctx)


def _dir_distance(a: str, b: str) -> int:
    """Directory hops between two repo-relative directories."""
    pa = a.split("/") if a else []
    pb = b.split("/") if b else []
    common = 0
    for x, y in zip(pa, pb, strict=False):
        if x != y:
            break
        common += 1
    return len(pa) + len(pb) - 2 * common


def _nearest_suffix_match(written: str, importer_dir: str, ctx: ResolverContext) -> str | None:
    """The repo file whose path ends with *written*, nearest the importer."""
    # Leading ``../`` segments already failed the importer-relative join.
    parts = [p for p in written.split("/") if p not in ("", ".", "..")]
    if not parts:
        return None
    candidates = ctx.stem_map.get(Path(parts[-1]).stem) or ()
    suffix = "/" + "/".join(parts)
    matches = [c for c in candidates if ("/" + c.lower()).endswith(suffix)]
    # ``min`` keeps the stem map's order among equally near files.
    return min(
        matches,
        key=lambda c: _dir_distance(posixpath.dirname(c), importer_dir),
        default=None,
    )


def _bare_name_rank(candidate: str, importer_rel: str, importer_dir: str) -> tuple[bool, int]:
    """Nearest first, after them the example and test headers that only such code includes."""
    aside = ("docs_example", "test")
    foreign = path_origin(candidate) in aside and path_origin(importer_rel) not in aside
    return foreign, _dir_distance(posixpath.dirname(candidate), importer_dir)


def _stem_fallback(
    module_path: str, importer_rel: str, importer_dir: str, ctx: ResolverContext
) -> str | None:
    """The repo file *module_path* most plausibly names, by file stem alone.

    An include with a directory part (``"storage/x.h"``) names a file whose
    path ends with that written path; when several do, the one nearest the
    importer wins, and when none does there is no edge: a same-named file
    elsewhere is a different header. ``"../x.h"`` counts as path-qualified,
    so it takes the nearest ``x.h``.

    A bare name keeps the stem rules, the nearest file first: the stem map
    holds every file of every kind, so ``"Clump.hpp"`` also sees ``Clump.cpp``. The exact file name
    wins; an include of a header otherwise takes only another header, never a
    translation unit or a non-C file that happens to share the stem. An
    include with no extension (``<format>``, ``<QString>``) names that exact
    file or nothing in the repo.
    """
    written = posixpath.normpath(module_path.replace("\\", "/").lower())
    if "/" in written:
        return _nearest_suffix_match(written, importer_dir, ctx)
    name = written
    candidates = [c for c in ctx.stem_map.get(Path(name).stem) or () if c != importer_rel]
    if len(candidates) > 1:
        candidates.sort(key=lambda c: _bare_name_rank(c, importer_rel, importer_dir))
    for candidate in candidates:
        if posixpath.basename(candidate).lower() == name:
            return candidate
    if "." not in name:
        return None
    if name.endswith(_HEADER_EXTS):
        return next((c for c in candidates if c.lower().endswith(_HEADER_EXTS)), None)
    return candidates[0] if candidates else None


def resolve_cpp_import(module_path: str, importer_path: str, ctx: ResolverContext) -> str | None:
    """Resolve a C/C++ ``#include`` to a repo-relative file path."""
    # An angle include arrives with its brackets on (``<assert.h>``); every
    # step below reads the bare path. Any path that lacks an absolute prefix is
    # a quoted include, which the importer-relative join catches. The
    # stdlib filter is conservative — bare names like ``vector`` resolve
    # to None which is what we want.
    angle_form = module_path.startswith("<") and module_path.endswith(">")
    module_path = module_path.strip("<>")
    # Treat stdlib-named includes as system headers unless a quoted include
    # matches a sibling file beside the includer (C/C++ `#include "threads.h"`
    # searches the includer's directory before system paths).
    system_form = False
    if module_path:
        from .cpp_workspace import is_stdlib_include

        if is_stdlib_include(module_path):
            if angle_form:
                system_form = True
            else:
                importer_rel, importer_dir = _normalise_importer(importer_path, ctx)
                candidate_rel = posixpath.normpath(posixpath.join(importer_dir, module_path))
                if candidate_rel not in ctx.path_set or candidate_rel == importer_rel:
                    system_form = True
    return _resolve_single(module_path, importer_path, ctx, system_form=system_form)
