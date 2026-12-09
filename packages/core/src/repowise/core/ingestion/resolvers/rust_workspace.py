"""Cargo workspace index — maps sibling crate names to their src/ directories.

A Cargo workspace declares member crates in the root ``Cargo.toml``::

    [workspace]
    members = ["crates/foo", "crates/bar"]

Each member is a directory containing its own ``Cargo.toml`` with a
``[package] name = "foo-thing"`` entry. Inside any sibling crate, a
``use foo_thing::baz`` should resolve to ``crates/foo/src/lib.rs``-rooted
modules (Cargo replaces ``-`` with ``_`` for the import identifier).

The index is built lazily on first access via
``ResolverContext.cargo_workspace_index`` and cached on the context.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path

import structlog

log = structlog.get_logger(__name__)


@dataclass(frozen=True)
class CargoDep:
    """A dependency declared in Cargo.toml."""

    name: str  # import name (may differ from package name)
    package: str  # actual crate name on crates.io
    is_path: bool  # True if path dependency
    path: str | None  # resolved repo-relative path for path deps


@dataclass(frozen=True)
class CargoCrate:
    """A workspace member crate."""

    name: str  # package name as it appears in Cargo.toml (may contain "-")
    src_dir: str  # repo-relative POSIX path to the crate's src/ directory
    dependencies: tuple[CargoDep, ...] = ()
    is_proc_macro: bool = False  # True if [lib] proc-macro = true
    bin_paths: tuple[str, ...] = ()  # repo-relative POSIX paths to [[bin]] entry points
    # repo-relative POSIX paths to [[test]]/[[bench]]/[[example]] entries that
    # name an explicit ``path`` — runner-loaded, not entry points (#2936).
    reachability_root_paths: tuple[str, ...] = ()
    # ``[lib] name``, when set. Cargo then imports the library by this name
    # rather than by the package name (``lev-core`` with ``name = "leviathan"``
    # is ``use leviathan::...``).
    lib_name: str | None = None

    @property
    def import_names(self) -> tuple[str, ...]:
        """Identifiers a ``use`` path can name this crate by, ``-`` already as ``_``."""
        names = [self.package_import_name]
        if self.lib_name:
            names.insert(0, self.lib_name.replace("-", "_"))
        return tuple(dict.fromkeys(names))

    @property
    def package_import_name(self) -> str:
        # Cargo replaces "-" with "_" for the Rust import identifier.
        return self.name.replace("-", "_")


@dataclass(frozen=True)
class CargoWorkspaceIndex:
    """Cargo workspace member index. Map from crate-import-name → src dir."""

    crates: tuple[CargoCrate, ...]
    workspace_dependencies: tuple[CargoDep, ...] = ()

    def lookup(self, import_prefix: str) -> str | None:
        """Find the src/ dir for a crate referenced as ``import_prefix::...``."""
        for crate in self.crates:
            if import_prefix in crate.import_names:
                return crate.src_dir
        return None

    def lookup_crate_for_file(self, file_path: str) -> CargoCrate | None:
        """Find the crate owning a given file path (longest prefix match)."""
        best: CargoCrate | None = None
        best_len = -1
        for crate in self.crates:
            # crate.src_dir is like "crates/foo/src"; check the parent dir
            crate_prefix = crate.src_dir.rsplit("/src", 1)[0] + "/"
            if file_path.startswith(crate_prefix) and len(crate_prefix) > best_len:
                best = crate
                best_len = len(crate_prefix)
        return best

    def is_file_in_proc_macro_crate(self, file_path: str) -> bool:
        """Check if a file belongs to a proc-macro crate."""
        crate = self.lookup_crate_for_file(file_path)
        return crate is not None and crate.is_proc_macro


def get_or_build_cargo_workspace_index(ctx) -> CargoWorkspaceIndex | None:
    """Lazily build (and cache) the Cargo workspace index for the current repo."""
    cached = getattr(ctx, "_cargo_workspace_index", "__unset__")
    if cached != "__unset__":
        return cached  # type: ignore[return-value]

    index = _build_cargo_workspace_index(ctx)
    ctx._cargo_workspace_index = index
    return index


def _parse_deps(
    raw: dict,
    crate_dir: Path,
    repo: Path,
    ws_deps: dict | None = None,
) -> tuple[CargoDep, ...]:
    """Parse a ``[dependencies]`` / ``[dev-dependencies]`` table into ``CargoDep`` tuples.

    When *ws_deps* is provided (the raw ``[workspace.dependencies]`` table),
    entries with ``workspace = true`` inherit their spec from it (Cargo 1.64+).
    """
    deps: list[CargoDep] = []
    for name, spec in raw.items():
        if isinstance(spec, str):
            deps.append(CargoDep(name=name, package=name, is_path=False, path=None))
        elif isinstance(spec, dict):
            # Workspace inheritance: { workspace = true } pulls from
            # [workspace.dependencies] in the root Cargo.toml.
            if spec.get("workspace") and ws_deps is not None:
                ws_spec = ws_deps.get(name, {})
                if isinstance(ws_spec, str):
                    deps.append(CargoDep(name=name, package=name, is_path=False, path=None))
                    continue
                elif isinstance(ws_spec, dict):
                    spec = {**ws_spec, **{k: v for k, v in spec.items() if k != "workspace"}}
                else:
                    continue

            package = spec.get("package", name)
            path_str = spec.get("path")
            resolved_path: str | None = None
            if path_str:
                abs_path = (crate_dir / path_str).resolve()
                try:
                    resolved_path = abs_path.relative_to(repo).as_posix()
                except ValueError:
                    resolved_path = None
            deps.append(
                CargoDep(
                    name=name,
                    package=package,
                    is_path=path_str is not None,
                    path=resolved_path,
                )
            )
    return tuple(deps)


# Tables, other than [[bin]], whose explicit-``path`` entries are
# runner-loaded rather than entry points (#2936).
_ROOT_TARGET_TABLES: tuple[str, ...] = ("test", "bench", "example")


def _parse_target_table(
    cargo_data: dict, table: str, member_rel: str, repo: Path
) -> tuple[str, ...]:
    """Extract explicit-``path`` entries from one Cargo target table.

    Only entries naming a ``path`` are read here: ``tests/*.rs``,
    ``benches/*.rs`` and ``examples/*.rs`` stay covered by the existing
    never-flag globs. Convention binaries are entry points, not just
    never-flagged files, and :func:`_convention_bin_paths` adds them.
    """
    entries = cargo_data.get(table, [])
    if not isinstance(entries, list):
        return ()
    paths: list[str] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        path_str = entry.get("path")
        if path_str:
            rel = f"{member_rel}/{path_str}" if member_rel else path_str
            paths.append(Path(rel).as_posix())
    return tuple(paths)


def _lib_name(cargo_data: dict) -> str | None:
    """The ``[lib] name`` a manifest sets, or ``None``."""
    lib_section = cargo_data.get("lib")
    if not isinstance(lib_section, dict):
        return None
    name = lib_section.get("name")
    return name if isinstance(name, str) and name else None


def _autobin_files(bin_dir: Path) -> list[Path]:
    """``src/bin/*.rs`` and ``src/bin/*/main.rs``, the binaries ``autobins`` finds."""
    if not bin_dir.is_dir():
        return []
    return sorted(bin_dir.glob("*.rs")) + sorted(bin_dir.glob("*/main.rs"))


def _named_bin_file(entry: object, crate_dir: Path, package_name: object) -> Path | None:
    """The file Cargo picks for a ``[[bin]]`` that names no ``path``, if any exists."""
    if not isinstance(entry, dict) or entry.get("path"):
        return None
    name = entry.get("name")
    if not isinstance(name, str) or not name:
        return None
    bin_dir = crate_dir / "src" / "bin"
    candidates = [bin_dir / f"{name}.rs", bin_dir / name / "main.rs"]
    if name == package_name:
        candidates.append(crate_dir / "src" / "main.rs")
    return next((c for c in candidates if c.is_file()), None)


def _convention_bin_paths(cargo_data: dict, member_rel: str, repo: Path) -> tuple[str, ...]:
    """The binaries Cargo finds under ``src/bin/`` without a ``path`` (#7177).

    With ``autobins`` on (the default) every ``src/bin/*.rs`` and
    ``src/bin/*/main.rs`` is a binary target. A ``[[bin]]`` that names no
    ``path`` is located by its ``name`` whatever ``autobins`` says:
    ``src/bin/<name>.rs``, then ``src/bin/<name>/main.rs``, then
    ``src/main.rs`` for the package's own name. Only files on disk count.
    """
    crate_dir = repo / member_rel if member_rel else repo
    package = cargo_data.get("package")
    package = package if isinstance(package, dict) else {}
    found = [] if package.get("autobins") is False else _autobin_files(crate_dir / "src" / "bin")
    entries = cargo_data.get("bin")
    for entry in entries if isinstance(entries, list) else ():
        located = _named_bin_file(entry, crate_dir, package.get("name"))
        if located is not None:
            found.append(located)
    paths = (Path(member_rel, f.relative_to(crate_dir)).as_posix() for f in found if f.is_file())
    return tuple(dict.fromkeys(paths))


def _parse_entry_targets(
    cargo_data: dict, member_rel: str, repo: Path
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """``(bin_paths, reachability_root_paths)`` for one manifest's target tables."""
    bin_paths = tuple(
        dict.fromkeys(
            _parse_target_table(cargo_data, "bin", member_rel, repo)
            + _convention_bin_paths(cargo_data, member_rel, repo)
        )
    )
    root_paths = tuple(
        path
        for table in _ROOT_TARGET_TABLES
        for path in _parse_target_table(cargo_data, table, member_rel, repo)
    )
    return bin_paths, root_paths


def _build_cargo_workspace_index(ctx) -> CargoWorkspaceIndex | None:
    repo_path = getattr(ctx, "repo_path", None)
    if not repo_path:
        return None

    root_toml = Path(repo_path) / "Cargo.toml"
    if not root_toml.exists():
        return None

    try:
        with open(root_toml, "rb") as f:
            root_data = tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError):
        return None

    workspace = root_data.get("workspace") or {}
    members = workspace.get("members") or []
    if not isinstance(members, list):
        return None

    crates: list[CargoCrate] = []
    repo = Path(repo_path).resolve()

    # Single-crate repo with a [package] at the root: still index it.
    # Raw workspace deps table for { workspace = true } inheritance
    ws_deps_raw = workspace.get("dependencies", {})

    root_pkg = root_data.get("package") or {}
    if root_pkg.get("name"):
        root_deps = _parse_deps(
            {**root_data.get("dependencies", {}),
             **root_data.get("dev-dependencies", {}),
             **root_data.get("build-dependencies", {})},
            Path(repo_path),
            repo,
            ws_deps=ws_deps_raw,
        )
        root_bins, root_roots = _parse_entry_targets(root_data, "", repo)
        crates.append(CargoCrate(
            name=str(root_pkg["name"]), src_dir="src",
            dependencies=root_deps, bin_paths=root_bins,
            reachability_root_paths=root_roots,
            lib_name=_lib_name(root_data),
        ))

    # Parse workspace-level shared dependencies
    ws_deps = _parse_deps(ws_deps_raw, Path(repo_path), repo)

    # Parse exclude patterns
    exclude_patterns = workspace.get("exclude", [])
    excluded_paths: set[Path] = set()
    for pattern in exclude_patterns:
        if isinstance(pattern, str):
            if pattern == ".":
                excluded_paths.add(repo)
            else:
                excluded_paths.update(p.resolve() for p in repo.glob(pattern))

    for member_pattern in members:
        if not isinstance(member_pattern, str):
            continue
        matched_paths = [repo] if member_pattern == "." else sorted(repo.glob(member_pattern))
        if not matched_paths:
            # Fallback to literal path for backward compat
            matched_paths = [(repo / member_pattern).resolve()]
        for member_path in matched_paths:
            member_path = member_path.resolve()
            if not member_path.is_dir():
                continue
            if member_path in excluded_paths:
                continue
            if member_path == repo and root_pkg.get("name"):
                continue
            try:
                member_rel = member_path.relative_to(repo).as_posix()
            except ValueError:
                continue
            member_toml = member_path / "Cargo.toml"
            if not member_toml.exists():
                continue
            try:
                with open(member_toml, "rb") as f:
                    member_data = tomllib.load(f)
            except (OSError, tomllib.TOMLDecodeError):
                continue
            pkg = member_data.get("package") or {}
            name = pkg.get("name")
            if not name:
                continue
            # Check if this is a proc-macro crate
            lib_section = member_data.get("lib", {})
            is_proc_macro = bool(
                lib_section.get("proc-macro", False) or lib_section.get("proc_macro", False)
            )
            src_dir = f"{member_rel}/src" if member_rel else "src"
            member_deps = _parse_deps(
                {**member_data.get("dependencies", {}),
                 **member_data.get("dev-dependencies", {}),
                 **member_data.get("build-dependencies", {})},
                member_path,
                repo,
                ws_deps=ws_deps_raw,
            )
            bin_paths, root_paths = _parse_entry_targets(member_data, member_rel, repo)
            crates.append(CargoCrate(
                name=str(name),
                src_dir=src_dir,
                dependencies=member_deps,
                is_proc_macro=is_proc_macro,
                bin_paths=bin_paths,
                reachability_root_paths=root_paths,
                lib_name=_lib_name(member_data),
            ))

    crates.extend(_discover_isolated_crates(ctx, repo, tuple(crates)))

    if not crates:
        return None
    log.debug("Built Cargo workspace index", crate_count=len(crates))
    return CargoWorkspaceIndex(crates=tuple(crates), workspace_dependencies=ws_deps)


def _discover_isolated_crates(
    ctx, repo: Path, existing: tuple[CargoCrate, ...]
) -> list[CargoCrate]:
    """Manifests the workspace walk above never reads, for their targets only.

    A crate with its own ``[workspace]`` or listed under the root's
    ``exclude`` (ripgrep's ``fuzz/`` is both) is invisible to the member walk
    entirely — fixing target parsing does nothing if the manifest is never
    opened. For every parsed ``.rs`` file no existing crate already owns, walk
    up to the nearest ``Cargo.toml`` and read its target tables.

    Only a manifest with explicit-path targets or convention binaries is
    kept, since only those keep a file alive (#2936, #7177). Its dependency
    tables are parsed like a member's, against its own directory and its own
    ``[workspace.dependencies]``, so the crate's path dependencies are known
    too.

    A file outside every crate's ``src/`` (a root binary at
    ``crates/core/main.rs``) can walk up to a manifest an existing crate was
    already read from; that manifest adds nothing and is skipped.
    """
    path_set = getattr(ctx, "path_set", None) or ()
    probe = CargoWorkspaceIndex(crates=existing)
    read_dirs = {(repo / crate.src_dir).parent for crate in existing}
    manifest_dirs: set[Path] = set()
    for path in path_set:
        if not path.endswith(".rs") or probe.lookup_crate_for_file(path) is not None:
            continue
        current = (repo / path).parent
        while True:
            if (current / "Cargo.toml").is_file():
                if current not in read_dirs:
                    manifest_dirs.add(current)
                break
            if current == repo or current.parent == current:
                break
            current = current.parent

    crates: list[CargoCrate] = []
    for manifest_dir in sorted(manifest_dirs):
        try:
            with open(manifest_dir / "Cargo.toml", "rb") as f:
                data = tomllib.load(f)
        except (OSError, tomllib.TOMLDecodeError):
            continue
        try:
            member_rel = manifest_dir.relative_to(repo).as_posix()
        except ValueError:
            continue
        if member_rel == ".":
            member_rel = ""
        bin_paths, root_paths = _parse_entry_targets(data, member_rel, repo)
        if not bin_paths and not root_paths:
            continue
        pkg_name = (data.get("package") or {}).get("name") or member_rel or "isolated"
        own_workspace = data.get("workspace") or {}
        deps = _parse_deps(
            {**data.get("dependencies", {}),
             **data.get("dev-dependencies", {}),
             **data.get("build-dependencies", {})},
            manifest_dir,
            repo,
            ws_deps=own_workspace.get("dependencies", {}),
        )
        crates.append(CargoCrate(
            name=str(pkg_name),
            src_dir=f"{member_rel}/src" if member_rel else "src",
            dependencies=deps,
            bin_paths=bin_paths,
            reachability_root_paths=root_paths,
            lib_name=_lib_name(data),
        ))
    return crates


def _crate_dir(crate: CargoCrate) -> str:
    """The crate's directory: its ``src_dir`` minus the trailing ``src``."""
    return "" if crate.src_dir == "src" else crate.src_dir.removesuffix("/src")


def _path_dep_target(dep: CargoDep, crate_dirs: set[str], ws_paths: dict[str, str]) -> str | None:
    """The indexed crate directory a path dependency lands on, or ``None``.

    A ``{ workspace = true }`` entry is resolved against the member rather
    than the workspace root, so it falls back to the root's
    ``[workspace.dependencies]`` path of that name, as the Cargo build-unit
    adapter does.
    """
    if not dep.is_path or dep.path is None:
        return None
    target = "" if dep.path == "." else dep.path
    if target not in crate_dirs:
        target = ws_paths.get(dep.name, target)
    return target if target in crate_dirs else None


def cargo_path_dependents(repo_root: str | Path) -> dict[str, frozenset[str]]:
    """Each indexed crate's directory, mapped to the crates that depend on it by path.

    Only a path dependency that lands on another indexed crate's directory
    counts; a crates.io dependency of the same name does not (#7177).
    """
    from types import SimpleNamespace

    index = _build_cargo_workspace_index(SimpleNamespace(repo_path=str(repo_root)))
    if index is None:
        return {}
    crate_dirs = {_crate_dir(crate) for crate in index.crates}
    ws_paths = {
        dep.name: ("" if dep.path == "." else dep.path)
        for dep in index.workspace_dependencies
        if dep.is_path and dep.path is not None
    }
    dependents: dict[str, set[str]] = {}
    for crate in index.crates:
        own = _crate_dir(crate)
        for dep in crate.dependencies:
            target = _path_dep_target(dep, crate_dirs, ws_paths)
            if target is not None and target != own:
                dependents.setdefault(target, set()).add(own)
    return {target: frozenset(users) for target, users in dependents.items()}
