"""The zombie-package pass: top-level packages nothing outside them depends on."""

from __future__ import annotations

import contextlib
import os
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ....code_origin import is_build_file
from ....entry_candidacy import is_reachability_root
from ....ids import framework_asset_path
from ....ingestion.build_roots import BuildRoots
from ....ingestion.package_roots import package_manifest_names
from ...published_packages import BuildFacts, jvm_deployed_modules
from ..constants import (
    _DEAD_CODE_EXEMPT_LANGUAGES,
    _NEVER_PACKAGE_DIRS,
    _PROJECT_FILE_SUFFIXES,
    _RUN_NOT_IMPORTED_LANGUAGES,
)
from ..entry_shape import defines_main_function, is_program
from ..file_reachability import _NON_DEPENDENCY_EDGES
from ..finding_helpers import _LINES_UNKNOWN, _is_synthetic_node
from ..jvm_reachability import defines_main
from ..models import DeadCodeFindingData, DeadCodeKind
from ..risk_factors import path_risk_factors

if TYPE_CHECKING:
    from ..analyzer import DeadCodeAnalyzer


class ZombiePackagePass:
    """Groups files by top-level directory and judges each package."""

    def __init__(self, ctx: DeadCodeAnalyzer) -> None:
        self.ctx = ctx
        self.graph = ctx.graph
        self._used_by_builds: frozenset[str] | None = None

    def run(self, whitelist: set[str]) -> list[DeadCodeFindingData]:
        """Detect monorepo packages with no incoming inter_package edges.

        A ``framework:`` anchor counts as a cross-package importer (framework
        wiring is a real dependency); an ``external:`` third-party one does not.
        """
        packages = self._packages()
        if len(packages) < 2:
            return []
        return [
            self._finding(pkg, files)
            for pkg, files in packages.items()
            if self._is_package_candidate(pkg, files, whitelist)
            and not self._has_cross_package_importer(pkg, files)
            and not self._build_uses(pkg)
        ]

    def _packages(self) -> dict[str, list[str]]:
        """Top-level directory -> the graph nodes under it."""
        packages: dict[str, list[str]] = {}
        for node in self.graph.nodes():
            if _is_synthetic_node(str(node)):
                continue
            parts = Path(str(node)).parts
            if len(parts) > 1:
                packages.setdefault(parts[0], []).append(str(node))
        return packages

    def _finding(self, pkg: str, files: list[str]) -> DeadCodeFindingData:
        """The zombie finding for *pkg*, which nothing outside it uses."""
        # A package total is only as known as its least-known file.
        counts = [
            self.ctx._file_line_count(f)
            for f in files
            if self.graph.nodes[f].get("node_type") != "symbol"
        ]
        known = [c for c in counts if c is not None]
        total_lines = sum(known) if len(known) == len(counts) else None
        evidence = [f"No inter-package imports into '{pkg}'"]
        if total_lines is None:
            evidence.append(_LINES_UNKNOWN)
        return DeadCodeFindingData(
            kind=DeadCodeKind.ZOMBIE_PACKAGE,
            file_path=pkg,
            symbol_name=None,
            symbol_kind=None,
            confidence=0.5,
            reason=f"Package '{pkg}' has no importers from other packages",
            lines=total_lines,
            evidence=evidence,
            safe_to_delete=False,
            risk_factors=list(path_risk_factors(pkg)),
            **self._package_git_activity(files),
        )

    def _is_package_candidate(self, pkg: str, files: list[str], whitelist: set[str]) -> bool:
        """Whether a top-level directory is a code package the zombie pass may judge."""
        if pkg in whitelist:
            return False
        # Skip known non-package dirs (.github, .vscode, docs, ...)
        # and any other dotfile directory at the repo root.
        if pkg in _NEVER_PACKAGE_DIRS or pkg.startswith("."):
            return False
        # A folder is a package only when it declares itself one: a Next.js
        # ``app/``, a ``benchmarks/`` folder or a Go ``cmd/`` has no manifest
        # and nothing is meant to import it.
        if not self._has_package_manifest(pkg, files):
            return False
        # A package that ships a program (shebang CLI, JVM or C# ``main``, a root
        # with a top-level ``main``) is run, never imported; one such file is
        # enough. A root alone is not (a Rust ``lib.rs`` is the library surface).
        # Test files, build-run source sets and symbol nodes are left out first.
        files = [
            f
            for f in files
            if (nd := self.graph.nodes.get(f, {})).get("node_type") != "symbol"
            and not nd.get("is_test")
            and not nd.get("is_never_flag")
        ]
        if any(
            is_program(f, self.ctx._source_map.get(f, b""))
            or defines_main(self.graph, f)
            or (is_reachability_root(self.graph.nodes[f]) and defines_main_function(self.graph, f))
            for f in files
        ):
            return False
        # A real package contains at least one source file something could
        # import. Config and data (YAML, JSON, MD, TOML) is metadata, and a
        # folder of Dockerfiles, shell scripts and build files is run, never
        # imported.
        return any(
            self.graph.nodes.get(f, {}).get("language", "unknown")
            not in _DEAD_CODE_EXEMPT_LANGUAGES | _RUN_NOT_IMPORTED_LANGUAGES
            and not is_build_file(f)
            for f in files
        )

    def _has_package_manifest(self, pkg: str, files: list[str]) -> bool:
        """Whether *pkg* holds a package manifest of its own, on disk or indexed.

        A top-level folder whose manifest sits at the repository root (a
        Python package built by the root ``pyproject.toml``) is the repository
        itself, not a package of it, so it is never a candidate.
        """
        names = {f.partition("/")[2] for f in files if f.count("/") == 1}
        if self.ctx._repo_root is not None:
            with contextlib.suppress(OSError):
                names.update(os.listdir(Path(self.ctx._repo_root) / pkg))
        manifests = package_manifest_names()
        return any(n in manifests or n.endswith(_PROJECT_FILE_SUFFIXES) for n in names)

    def _has_cross_package_importer(self, pkg: str, files: list[str]) -> bool:
        """Whether anything outside *pkg* depends on a file inside it."""
        for f in files:
            for pred, _f, edge_data in self.graph.in_edges(f, data=True):
                # Committed together is history, not a dependency.
                if edge_data.get("edge_type") in _NON_DEPENDENCY_EDGES:
                    continue
                pred_str = str(pred)
                if pred_str.startswith("external:"):
                    # Third-party imports don't count as cross-package
                    # importers; framework: synthetic anchors do.
                    continue
                # A scene sits in a package like a file does.
                pred_parts = Path(framework_asset_path(pred_str) or pred_str).parts
                if len(pred_parts) > 0 and pred_parts[0] != pkg:
                    return True
        return False

    def _build_uses(self, pkg: str) -> bool:
        """Whether a build outside *pkg* depends on it without importing its code.

        A unit elsewhere declares a dependency on a unit in *pkg* (a Gradle
        ``testImplementation project(':pkg')``, a Maven ``test``-scope
        dependency), or another Gradle build composes *pkg* in (``includeBuild``,
        ``buildSrc``), which is how a build loads the plugins it applies.
        Deleting *pkg* breaks that build either way. A module that builds an
        application or a war is what the repository deploys, so nothing
        depends on it.
        """
        if self._used_by_builds is None:
            self._used_by_builds = self._packages_builds_use()
        return pkg in self._used_by_builds

    def _packages_builds_use(self) -> frozenset[str]:
        """Every top-level package :meth:`_build_uses` is true for, found in one pass."""
        repo = Path(self.ctx._repo_root) if self.ctx._repo_root is not None else None
        used = {_top(module) for module in jvm_deployed_modules(BuildFacts(repo_root=repo))}
        used |= self._unit_dependencies()
        used |= self._cargo_path_dependencies(repo)
        paths = (
            str(n)
            for n, data in self.graph.nodes(data=True)
            if data.get("node_type") != "symbol" and not _is_synthetic_node(str(n))
        )
        roots = BuildRoots(str(repo) if repo is not None else None, paths)
        used |= {_top(other) for root, other in roots.compositions() if _top(root) != _top(other)}
        return frozenset(used - {""})

    def _unit_dependencies(self) -> set[str]:
        """Top-level packages another package's build unit depends on."""
        index = self.ctx._build_units
        used: set[str] = set()
        for unit in index.units.values() if index is not None else ():
            deps = (index.unit(dep) for dep in unit.deps)
            used |= {_top(d.root) for d in deps if d is not None} - {_top(unit.root)}
        return used

    def _cargo_path_dependencies(self, repo: Path | None) -> set[str]:
        """Top-level packages another Cargo member declares as a path dependency.

        Only dependencies the Cargo workspace index resolves to a member folder
        count; a crates.io dependency with the same name does not.
        """
        if repo is None:
            return set()
        from types import SimpleNamespace

        from ....ingestion.resolvers.rust_workspace import get_or_build_cargo_workspace_index

        path_set = {
            str(n)
            for n, data in self.graph.nodes(data=True)
            if data.get("node_type") != "symbol" and not _is_synthetic_node(str(n))
        }
        if not any(p.endswith(".rs") or p.endswith("Cargo.toml") for p in path_set):
            return set()
        index = get_or_build_cargo_workspace_index(
            SimpleNamespace(repo_path=repo, path_set=path_set)
        )
        if index is None:
            return set()
        member_dirs = {
            "" if crate.src_dir == "src" else crate.src_dir.removesuffix("/src")
            for crate in index.crates
        }
        used: set[str] = set()
        for crate in index.crates:
            crate_dir = "" if crate.src_dir == "src" else crate.src_dir.removesuffix("/src")
            crate_pkg = _top(crate_dir)
            for dep in crate.dependencies:
                if not dep.is_path or dep.path is None:
                    continue
                target_dir = "" if dep.path == "." else dep.path
                if target_dir not in member_dirs:
                    continue
                target_pkg = _top(target_dir)
                if target_pkg and target_pkg != crate_pkg:
                    used.add(target_pkg)
        return used

    def _package_git_activity(self, files: list[str]) -> dict[str, Any]:
        """Latest commit, 90-day commits, most common owner and age across *files*."""
        pkg_last_commit: datetime | None = None
        pkg_total_commits_90d = 0
        pkg_owner: str | None = None
        owner_counts: dict[str, int] = {}
        for f in files:
            # git_meta_map values are plain dicts: read them with .get().
            gm = self.ctx.git_meta_map.get(f)
            if gm is None:
                continue
            f_last = gm.get("last_commit_at")
            if f_last and (pkg_last_commit is None or f_last > pkg_last_commit):
                pkg_last_commit = f_last
            pkg_total_commits_90d += gm.get("commit_count_90d", 0) or 0
            f_owner = gm.get("primary_owner_name")
            if f_owner:
                owner_counts[f_owner] = owner_counts.get(f_owner, 0) + 1
        if owner_counts:
            pkg_owner = max(owner_counts, key=lambda k: owner_counts[k])
        pkg_age_days: int | None = None
        if pkg_last_commit:
            pkg_age_days = self.ctx.days_since(pkg_last_commit)
        return {
            "last_commit_at": pkg_last_commit,
            "commit_count_90d": pkg_total_commits_90d,
            "primary_owner": pkg_owner,
            "age_days": pkg_age_days,
        }


def _top(path: str) -> str:
    """The top-level directory of repo-relative *path*, ``""`` for the root."""
    return path.partition("/")[0]
