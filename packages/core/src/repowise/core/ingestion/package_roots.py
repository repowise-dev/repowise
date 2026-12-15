"""Which directories of a repo are package roots, read from disk.

One walk, one manifest list. The list is
:meth:`LanguageRegistry.package_manifest_filenames` — the single source of
truth for "is this directory a package" — so registering a language grants a
repo in that language monorepo bucketing with no second edit here.

Why a disk scan rather than the indexed file list: the health analyzer used to
derive package roots from ``parsed_files``, and the traverser drops any file
whose language it cannot detect. Measured on the current tree, 18 manifest
names are dropped that way — ``go.mod``, ``pom.xml``, ``build.gradle``,
``Gemfile``, ``build.sbt``, ``deps.edn``, ``rebar.config`` and ``setup.cfg``
among them — so Go, Maven, Groovy-Gradle, Ruby, Scala, Clojure and Erlang
monorepos silently got the top-level-directory fallback. Reading the manifests'
*paths* off disk needs no parse, no embedding and no ingestion: a package root
is a directory name, and nothing here opens a manifest.

A manifest whose name varies per package, the .NET ``.csproj``, is a glob
(:meth:`LanguageRegistry.package_manifest_globs`) matched in the same walk, and
the scan records the matching file names (``Shop.csproj``). Exact-name readers
of the manifest list (monorepo detection among them) never see these names.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable, Collection, Iterable, Mapping
from collections.abc import Set as AbstractSet
from pathlib import Path

from ..fs_walk import PRUNED_DIRS, walk_repo
from .languages.registry import REGISTRY as _LANG_REGISTRY

#: The platform host projects ``flutter create`` writes beside ``pubspec.yaml``.
#: Their Gradle and CocoaPods manifests build the one Flutter app; they are not
#: packages of their own, so a single app never reads as a monorepo.
FLUTTER_HOST_DIRS: frozenset[str] = frozenset(
    {"android", "ios", "macos", "linux", "windows", "web"}
)
_FLUTTER_MANIFEST = "pubspec.yaml"


def _is_flutter_app(directory: Path) -> bool:
    """Whether *directory*'s ``pubspec.yaml`` depends on the Flutter SDK; a
    plain Dart package's ``web/`` may be a package of its own."""
    try:
        text = (directory / _FLUTTER_MANIFEST).read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return False
    return "flutter" in text


def package_manifest_names() -> frozenset[str]:
    """The manifest filenames that mark a directory as a package root."""
    return _LANG_REGISTRY.package_manifest_filenames()


def _manifests_in(filenames: Collection[str], names: frozenset[str]) -> frozenset[str]:
    """The package manifests among *filenames*: exact *names* and glob matches."""
    return names.intersection(filenames).union(filter(_LANG_REGISTRY.matches_package_manifest_glob, filenames))


def _default_prune(repo_root: Path) -> Callable[[Path], bool]:
    """Traversal's own boundary test, imported lazily to avoid a cycle.

    ``walk_repo`` already prunes vendored directories and nested checkouts,
    but not gitignored ones, and a gitignored tree can be large: this repo's
    ``packages/vscode/.vscode-test`` is a downloaded VS Code archive carrying
    500 vendored ``package.json`` files. Reusing the traverser's test rather
    than restating it also means the scan stops exactly where indexing stops.

    Stock settings on purpose. A repo indexed with ``--include-nested-repos``
    analyzes files the default traverser prunes, so a manifest inside a nested
    repo is not seen as a package root and those files keep the top-level
    fallback. Every writer of ``module`` resolves roots the same way, so they
    agree; passing per-repo settings to some callers and not others is what
    would make them disagree, and disagreement means each ``repowise update``
    reports work forever.
    """
    from .traverser import FileTraverser

    return FileTraverser(repo_root).dir_chain_skipped


def scan_package_roots(
    repo_root: str | os.PathLike[str],
    *,
    is_pruned: Callable[[Path], bool] | None = None,
    prune_nested_git: bool = True,
) -> set[str]:
    """Repo-relative POSIX directories holding a package manifest.

    The directory set of :func:`scan_package_manifests`; see it for the walk.
    """
    return set(
        scan_package_manifests(repo_root, is_pruned=is_pruned, prune_nested_git=prune_nested_git)
    )


def scan_package_manifests(
    repo_root: str | os.PathLike[str],
    *,
    is_pruned: Callable[[Path], bool] | None = None,
    prune_nested_git: bool = True,
) -> dict[str, frozenset[str]]:
    """Each package root mapped to the manifest filenames found in it.

    A manifest at the repo root is omitted: it would put every file in one
    bucket, which is the degenerate case package attribution exists to avoid.

    Walks via :func:`~repowise.core.fs_walk.walk_repo`, so vendored trees,
    nested git repos and junction cycles are already excluded. ``is_pruned``
    adds the ignore-file layer on top: it receives each candidate directory as
    a repo-relative :class:`Path` and returns True to skip it and everything
    beneath it. It defaults to a stock :class:`FileTraverser`'s boundary test;
    pass a configured traverser's :meth:`~FileTraverser.dir_chain_skipped` (or
    use :meth:`FileTraverser.package_root_dirs`) when the repo has submodule
    or exclude settings. ``prune_nested_git=False`` descends into nested
    checkouts, for a traverser opted into indexing them.
    """
    root = Path(repo_root)
    if is_pruned is not None or not prune_nested_git:
        return _walk_manifests(root, is_pruned, prune_nested_git)
    key = (str(root.resolve()), _head_commit(root))
    if key[1] is None:
        return _walk_manifests(root, None, True)
    cached = _SCANS.pop(key, None)
    if cached is None:
        cached = _walk_manifests(root, None, True)
    _SCANS[key] = cached
    while len(_SCANS) > _SCAN_CACHE_SIZE:
        del _SCANS[next(iter(_SCANS))]
    return dict(cached)


def package_roots_above(repo_root: str | os.PathLike[str], paths: Iterable[str]) -> set[str]:
    """The roots :func:`scan_package_roots` finds among the directories above *paths*.

    Those are the only roots :func:`module_for` can return for *paths*, so for
    them the answer is the full scan's. Only those directories are listed,
    so the cost follows the paths rather than the size of the tree.

    Each directory gets the walk's pruning: a pruned name, the traverser's
    boundary, a nested checkout (its own ``.git``), and any of these on a
    parent. Ceiling: link pruning and the walk's depth cap are not repeated,
    because git tracks no file beneath a linked directory; a path under a
    link or 64 levels deep could see a root the walk skips.
    """
    root = Path(repo_root)
    prune = _default_prune(root)
    names = package_manifest_names()
    dirs: set[str] = set()
    for path in paths:
        parts = path.replace("\\", "/").split("/")
        dirs.update("/".join(parts[:i]) for i in range(1, len(parts)))
    found: dict[str, frozenset[str] | None] = {}
    # Shallowest first, so a pruned parent is decided before its children.
    for rel in sorted(dirs, key=lambda d: d.count("/")):
        parent = rel.rpartition("/")[0]
        pruned = bool(parent) and found.get(parent) is None
        found[rel] = None if pruned else _listed_manifests(root, rel, prune, names)
    return {rel for rel, manifests in found.items() if manifests}


def _listed_manifests(
    root: Path, rel: str, prune: Callable[[Path], bool], names: frozenset[str]
) -> frozenset[str] | None:
    """The manifests in *rel*, or None when the walk would not enter it."""
    parent, _, name = rel.rpartition("/")
    if name in PRUNED_DIRS or prune(Path(rel)):
        return None
    if name in FLUTTER_HOST_DIRS and _is_flutter_app(root / parent):
        return None
    try:
        with os.scandir(root / rel) as listing:
            entries = [(e.name, e.is_dir()) for e in listing]
    except OSError:
        return None
    if any(name == ".git" for name, _ in entries):
        return None
    return _manifests_in([name for name, is_dir in entries if not is_dir], names)


#: Stock-settings scans by (checkout, HEAD commit), most recent last: health,
#: the plan finalizers and Fix first share one walk per update, and another
#: checkout or commit scans again. Ceiling: a manifest added or removed without
#: a new commit keeps the cached roots until the next commit; upgrade by
#: keying on the manifests' mtimes if working-tree updates need it.
_SCANS: dict[tuple[str, str | None], dict[str, frozenset[str]]] = {}
_SCAN_CACHE_SIZE = 4


def _head_commit(root: Path) -> str | None:
    """The commit *root* is checked out at, or None outside git."""
    try:
        done = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=root,
            capture_output=True,
            stdin=subprocess.DEVNULL,
            text=True,
            timeout=10,
        )
    except (subprocess.TimeoutExpired, OSError):
        return None
    sha = done.stdout.strip()
    return sha if done.returncode == 0 and sha else None


def _walk_manifests(
    root: Path, is_pruned: Callable[[Path], bool] | None, prune_nested_git: bool
) -> dict[str, frozenset[str]]:
    names = package_manifest_names()
    prune = is_pruned if is_pruned is not None else _default_prune(root)
    roots: dict[str, frozenset[str]] = {}

    for dirpath, dirnames, filenames in walk_repo(root, prune_nested_git=prune_nested_git):
        rel_dir = Path(dirpath).relative_to(root)
        # Prune in place so the walk never descends — the point of the scan is
        # to be cheap enough to run on every update.
        dirnames[:] = [d for d in dirnames if not prune(rel_dir / d)]
        if _FLUTTER_MANIFEST in filenames and _is_flutter_app(Path(dirpath)):
            dirnames[:] = [d for d in dirnames if d not in FLUTTER_HOST_DIRS]
        if rel_dir == Path():
            continue
        matched = _manifests_in(filenames, names)
        if matched:
            roots[rel_dir.as_posix()] = matched

    return roots


def module_for(rel_path: str, package_roots: AbstractSet[str]) -> str | None:
    """The package boundary *rel_path* belongs to, or its top-level directory.

    ``module`` is the directory/package axis and nothing else. It used to be
    ``community_label or top_level_dir``, which mixed two namespaces in one
    field: graph community labels are semantic clusters named after a member
    directory, so a file could report a module it does not live in (measured on
    this repo: 1,355 of 3,263 files, e.g. every ``packages/api-client`` source
    file reporting ``tests/unit``). Worse, only the full-index path ever passed
    a community map, so which namespace a row carried depended on which code
    path last wrote it.

    The top-level directory alone is not enough either: on a monorepo it
    buckets 69% of this repo under ``packages``. So prefer the deepest
    enclosing package root and fall back to the top-level directory, which is
    exactly the old behaviour on a repo with no nested packages.

    Root-level files return ``None`` so the rollup does not grow a phantom
    ``""`` bucket.
    """
    norm = rel_path.replace("\\", "/")
    if "/" not in norm:
        return None
    if package_roots:
        parts = norm.split("/")
        # Deepest first, so a nested package wins over the one containing it.
        for i in range(len(parts) - 1, 0, -1):
            candidate = "/".join(parts[:i])
            if candidate in package_roots:
                return candidate
    head = norm.split("/", 1)[0]
    return head or None


def owning_package(
    rel_path: str,
    manifests: Mapping[str, frozenset[str]],
    manifest_name: str,
    accepts: Callable[[str], bool],
) -> str | None:
    """The deepest package root above *rel_path* holding *manifest_name* that
    *accepts* takes, else the repository root (``""``) when it does, else None.

    *manifests* is :func:`scan_package_manifests`'s map, which leaves the root
    out; *accepts* gets a root directory and reads whatever its language needs
    from that manifest (a JS test script, say). One lookup for any ecosystem.
    """
    roots = {root for root, names in manifests.items() if manifest_name in names}
    current = rel_path.replace("\\", "/")
    while (owner := module_for(current, roots)) in roots:
        if accepts(owner):
            return owner
        current = owner
    return "" if accepts("") else None


def package_roots_from_paths(all_paths: set[str]) -> set[str]:
    """Package roots inferred from a file list, for callers with no checkout.

    The fallback when :func:`scan_package_roots` cannot run. It sees only
    manifests the traverser emitted, so it misses every language in the dropped
    list above — which is the gap the disk scan exists to close.
    """
    names = package_manifest_names()
    roots: set[str] = set()
    for p in all_paths:
        norm = p.replace("\\", "/")
        if "/" not in norm:
            continue
        head, base = norm.rsplit("/", 1)
        if _manifests_in((base,), names):
            roots.add(head)
    return roots
