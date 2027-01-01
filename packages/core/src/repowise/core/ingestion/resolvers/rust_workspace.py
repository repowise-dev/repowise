"""Cargo workspace index — maps sibling crate names to their src/ directories.

A Cargo workspace declares member crates in the root ``Cargo.toml``::

    [workspace]
    members = ["crates/foo", "crates/bar"]

The manifest may also sit below the repo root (``native/Cargo.toml``), and a
repo may hold several. Each member is a directory containing its own ``Cargo.toml`` with a
``[package] name = "foo-thing"`` entry. Inside any sibling crate, a
``use foo_thing::baz`` should resolve to ``crates/foo/src/lib.rs``-rooted
modules (Cargo replaces ``-`` with ``_`` for the import identifier).

The index is built lazily on first access via
``ResolverContext.cargo_workspace_index`` and cached on the context.
"""

from __future__ import annotations

import posixpath
from collections.abc import Iterator
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path

import structlog

from repowise.core.one_file import only_this_file

from ..workspace_members import read_toml_or_none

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
    #: The directory of ``[lib] path``, when set.
    lib_dir: str | None = None
    #: The directory of the workspace the crate was read from, "" at the repo root.
    workspace: str = ""

    @property
    def source_dir(self) -> str:
        """The directory of the library's root file. Ceiling: a root file that
        ``[lib] path`` names neither ``lib.rs`` nor ``main.rs`` is not found there."""
        return self.src_dir if self.lib_dir is None else self.lib_dir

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

    def lookup(self, import_prefix: str, importer: str | None = None) -> str | None:
        """Find the src/ dir for a crate referenced as ``import_prefix::...``, by the name
        the crate of the file *importer* gives it (``tui = { package = "helix-tui" }``)."""
        if importer is not None and self._renamed:
            crate = self.lookup_crate_for_file(importer)
            # A file beside ``src/`` is of the package at the root.
            around = crate.src_dir if crate is not None else "src"
            renamed = self._renamed.get((around, import_prefix))
            if renamed is not None:
                return self.sources.get(renamed)
        return self.sources.get(import_prefix)

    @cached_property
    def _renamed(self) -> dict[tuple[str, str], str]:
        """The import name of the package behind each dependency that a crate, told by its
        src/ dir, calls by another name."""
        return {
            (crate.src_dir, dep.name.replace("-", "_")): dep.package.replace("-", "_")
            for crate in self.crates
            for dep in crate.dependencies
            if dep.package != dep.name
        }

    @cached_property
    def sources(self) -> dict[str, str]:
        """The src/ dir of each crate by import name. The first crate wins inside a
        workspace, and a name that two workspaces use is left out."""
        found: dict[str, CargoCrate] = {}
        shared: set[str] = set()
        for crate in self.crates:
            for name in crate.import_names:
                if found.setdefault(name, crate).workspace != crate.workspace:
                    shared.add(name)
        return {name: crate.source_dir for name, crate in found.items() if name not in shared}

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
    ws_root: Path | None = None,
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
            dep_base = crate_dir
            # Workspace inheritance: { workspace = true } pulls from
            # [workspace.dependencies] in the root Cargo.toml.
            if spec.get("workspace") and ws_deps is not None:
                ws_spec = ws_deps.get(name, {})
                if isinstance(ws_spec, str):
                    deps.append(CargoDep(name=name, package=name, is_path=False, path=None))
                    continue
                elif isinstance(ws_spec, dict):
                    member_spec = {k: v for k, v in spec.items() if k != "workspace"}
                    if "path" in ws_spec and "path" not in member_spec and ws_root is not None:
                        dep_base = ws_root
                    spec = {**ws_spec, **member_spec}
                else:
                    continue

            package = spec.get("package", name)
            path_str = spec.get("path")
            resolved_path: str | None = None
            if path_str:
                abs_path = (dep_base / path_str).resolve()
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

    Only entries naming a ``path`` carry any signal here: Cargo already
    discovers ``src/bin/*.rs``, ``tests/*.rs``, ``benches/*.rs`` and
    ``examples/*.rs`` by convention, and those stay covered by the existing
    never-flag globs — adding them again would just duplicate a root that
    already exists.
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


def _lib_dir(cargo_data: dict, member_rel: str) -> str | None:
    """The directory of the file ``[lib] path`` names, or ``None``."""
    lib_section = cargo_data.get("lib")
    path = lib_section.get("path") if isinstance(lib_section, dict) else None
    if not isinstance(path, str) or not path:
        return None
    return posixpath.dirname(posixpath.normpath(posixpath.join(member_rel, path)))


def _lib_name(cargo_data: dict) -> str | None:
    """The ``[lib] name`` a manifest sets, or ``None``."""
    lib_section = cargo_data.get("lib")
    if not isinstance(lib_section, dict):
        return None
    name = lib_section.get("name")
    return name if isinstance(name, str) and name else None


def _bin_target_paths(cargo_data: dict, member_rel: str, repo: Path) -> tuple[str, ...]:
    """All ``[[bin]]`` entry-point paths for a manifest.

    Includes explicit-path ``[[bin]]`` entries, pathless ``[[bin]]`` entries
    resolved by Cargo's naming rule (``src/bin/<name>.rs``,
    ``src/bin/<name>/main.rs``, or ``src/main.rs`` when ``name`` matches the
    package name), and convention binaries under ``src/bin/`` unless
    ``[package] autobins = false``.
    """
    paths = list(_parse_target_table(cargo_data, "bin", member_rel, repo))
    member_dir = repo / member_rel if member_rel else repo
    prefix = f"{member_rel}/" if member_rel else ""
    pkg = cargo_data.get("package")
    pkg = pkg if isinstance(pkg, dict) else {}
    pkg_name = pkg.get("name") if isinstance(pkg.get("name"), str) else None

    entries = cargo_data.get("bin", [])
    if isinstance(entries, list):
        for entry in entries:
            if not isinstance(entry, dict) or entry.get("path"):
                continue
            name = entry.get("name")
            if not isinstance(name, str) or not name:
                continue
            candidates = [f"src/bin/{name}.rs", f"src/bin/{name}/main.rs"]
            if name == pkg_name:
                candidates.append("src/main.rs")
            for rel in candidates:
                if (member_dir / rel).is_file():
                    paths.append(f"{prefix}{rel}")
                    break

    if pkg.get("autobins", True) is not False:
        bin_dir = member_dir / "src" / "bin"
        if bin_dir.is_dir():
            for match in sorted(bin_dir.glob("*.rs")):
                if match.is_file():
                    paths.append(f"{prefix}src/bin/{match.name}")
            for match in sorted(bin_dir.glob("*/main.rs")):
                if match.is_file():
                    paths.append(f"{prefix}src/bin/{match.parent.name}/main.rs")

    return tuple(dict.fromkeys(paths))


def _parse_entry_targets(
    cargo_data: dict, member_rel: str, repo: Path
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """``(bin_paths, reachability_root_paths)`` for one manifest's target tables."""
    bin_paths = _bin_target_paths(cargo_data, member_rel, repo)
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
    repo = Path(repo_path).resolve()

    crates: list[CargoCrate] = []
    ws_deps: list[CargoDep] = []
    for root in _workspace_roots(ctx, repo):
        data = read_toml_or_none(root / "Cargo.toml")
        if data is None:
            continue
        crates.extend(_workspace_crates(root, data, repo))
        with only_this_file("cargo workspace", root / "Cargo.toml"):
            ws_deps.extend(_parse_deps(_table(_workspace_table(data), "dependencies"), root, repo))
    crates.extend(_discover_isolated_crates(ctx, repo, tuple(crates)))

    if not crates:
        return None
    log.debug("Built Cargo workspace index", crate_count=len(crates))
    return CargoWorkspaceIndex(crates=tuple(crates), workspace_dependencies=tuple(ws_deps))


def _workspace_roots(ctx, repo: Path) -> list[Path]:
    """The repo root when it has a manifest, else the topmost manifest above each
    ``.rs`` file (``native/Cargo.toml``)."""
    if (repo / "Cargo.toml").is_file():
        return [repo]
    folders = {Path(p).parent for p in _rust_paths(ctx)}
    above = {folder: folder.parents for folder in folders}
    has_manifest = {
        folder: (repo / folder / "Cargo.toml").is_file()
        for folder in folders.union(*above.values())
    }
    topmost = {
        next((f for f in reversed((folder, *parents)) if has_manifest[f]), None)
        for folder, parents in above.items()
    }
    return sorted(repo / folder for folder in topmost if folder is not None)


def _rust_paths(ctx) -> Iterator[str]:
    return (p for p in getattr(ctx, "path_set", None) or () if p.endswith(".rs"))


def _table(data: dict, key: str) -> dict:
    """The table *key* of a manifest, empty when something else is written there."""
    table = data.get(key)
    return table if isinstance(table, dict) else {}


def _workspace_table(data: dict) -> dict:
    return _table(data, "workspace")


def _workspace_crates(root: Path, data: dict, repo: Path) -> Iterator[CargoCrate]:
    """The package of the manifest at *root* and the members it lists."""
    workspace = _workspace_table(data)
    ws_deps = _table(workspace, "dependencies")
    own_package = bool(_table(data, "package").get("name"))
    if own_package:
        with only_this_file("cargo workspace", root / "Cargo.toml"):
            yield _read_crate(data, data["package"]["name"], root, root, repo, ws_deps)
    for member in _member_dirs(root, workspace):
        if member == root and own_package:
            continue
        member_data = read_toml_or_none(member / "Cargo.toml") if member.is_dir() else None
        name = _table(member_data or {}, "package").get("name")
        if member_data and name and member.is_relative_to(repo):
            with only_this_file("cargo workspace", member / "Cargo.toml"):
                yield _read_crate(member_data, name, member, root, repo, ws_deps)


def _member_dirs(root: Path, workspace: dict) -> Iterator[Path]:
    """The directories ``[workspace] members`` names, less those it excludes."""
    members = workspace.get("members") or []
    if not isinstance(members, list):
        return
    exclude = workspace.get("exclude")
    excluded = {
        path
        for pattern in (exclude if isinstance(exclude, list) else ())
        for path in _matches(root, pattern)
    }
    for pattern in members:
        # A literal path is kept for a pattern that matches nothing.
        for path in _matches(root, pattern) or _literal(root, pattern):
            if path not in excluded:
                yield path


def _matches(root: Path, pattern: object) -> list[Path]:
    if not isinstance(pattern, str):
        return []
    try:
        return [root] if pattern == "." else [p.resolve() for p in sorted(root.glob(pattern))]
    except (NotImplementedError, ValueError):  # "/target", "": no pattern inside the workspace
        return []


def _literal(root: Path, pattern: object) -> list[Path]:
    try:
        return [(root / pattern).resolve()] if isinstance(pattern, str) else []
    except ValueError:  # a NUL byte
        return []


def _relative(path: Path, repo: Path) -> str:
    """*path* from *repo*, "" for the repo itself."""
    rel = path.relative_to(repo).as_posix()
    return "" if rel == "." else rel


def _read_crate(
    data: dict, name: object, folder: Path, workspace: Path, repo: Path, ws_deps: dict
) -> CargoCrate:
    """The crate whose manifest *data* sits in *folder*."""
    rel = _relative(folder, repo)
    lib = data.get("lib")
    lib = lib if isinstance(lib, dict) else {}
    tables = ("dependencies", "dev-dependencies", "build-dependencies")
    dependencies = {k: v for table in tables for k, v in _table(data, table).items()}
    bin_paths, root_paths = _parse_entry_targets(data, rel, repo)
    return CargoCrate(
        name=str(name),
        src_dir=f"{rel}/src" if rel else "src",
        dependencies=_parse_deps(
            dependencies, folder, repo, ws_deps=ws_deps, ws_root=workspace
        ),
        is_proc_macro=bool(lib.get("proc-macro") or lib.get("proc_macro")),
        bin_paths=bin_paths,
        reachability_root_paths=root_paths,
        lib_name=_lib_name(data),
        lib_dir=_lib_dir(data, rel),
        workspace=_relative(workspace, repo),
    )


def _discover_isolated_crates(
    ctx, repo: Path, existing: tuple[CargoCrate, ...]
) -> list[CargoCrate]:
    """Manifests the workspace walk above never reads, for their targets only.

    A crate with its own ``[workspace]`` or listed under the root's
    ``exclude`` (ripgrep's ``fuzz/`` is both) is invisible to the member walk
    entirely — fixing target parsing does nothing if the manifest is never
    opened. For every parsed ``.rs`` file no existing crate already owns, walk
    up to the nearest ``Cargo.toml`` and read its target tables.

    Only a manifest with explicit-path targets is kept, since only those keep
    a file alive (#2936). Its dependency tables are parsed like a member's,
    against its own directory and its own ``[workspace.dependencies]``, so
    the crate's path dependencies are known too.

    A file outside every crate's ``src/`` (a root binary at
    ``crates/core/main.rs``) can walk up to a manifest an existing crate was
    already read from; that manifest adds nothing and is skipped.
    """
    probe = CargoWorkspaceIndex(crates=existing)
    read_dirs = {(repo / crate.src_dir).parent for crate in existing}
    manifest_dirs: set[Path] = set()
    for path in _rust_paths(ctx):
        if probe.lookup_crate_for_file(path) is not None:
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
        data = read_toml_or_none(manifest_dir / "Cargo.toml")
        if data is None or not manifest_dir.is_relative_to(repo):
            continue
        rel = _relative(manifest_dir, repo)
        with only_this_file("cargo workspace", manifest_dir / "Cargo.toml"):
            if not any(_parse_entry_targets(data, rel, repo)):
                continue
            name = _table(data, "package").get("name") or rel or "isolated"
            ws_deps = _table(_workspace_table(data), "dependencies")
            crates.append(_read_crate(data, name, manifest_dir, repo, repo, ws_deps))
    return crates
