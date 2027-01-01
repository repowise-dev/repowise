from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Mapping
from pathlib import Path
from posixpath import join
from typing import TYPE_CHECKING, Any, NamedTuple

from ..call_receiver_typing.swift_abroad import module_maps
from ..call_receiver_typing.swift_modules import folders_above
from ..resolvers.rust_workspace import CargoCrate, get_or_build_cargo_workspace_index

if TYPE_CHECKING:
    from ..models import Symbol
    from ..resolvers import ResolverContext
    from .native_bridges import SourceFile

    Claim = tuple[str, str]
    Definition = tuple[str, Symbol]

_NO_MANGLE_RE = re.compile(r"no_mangle|unsafe\s*\(\s*no_mangle\s*,?\s*\)")
_EXPORT_NAME_RE = re.compile(r"(?:unsafe\s*\(\s*)?export_name\s*=\s*(?P<value>.*)", re.DOTALL)
_LITERAL_NAME_RE = re.compile(r'"(?P<name>[A-Za-z_]\w*)"[\s,)]*')
_LINKABLE_TYPES = frozenset({"staticlib", "cdylib"})
_APPLE_SYSTEM_LIBRARIES = frozenset(
    {
        "System", "archive", "bz2", "c", "c++", "c++abi", "compression", "curl", "dl",
        "edit", "iconv", "icucore", "lzma", "m", "ncurses", "objc", "pthread", "resolv",
        "sqlite3", "xml2", "xslt", "z",
    }
)  # fmt: skip


def rust_export_keys(sym: Symbol, file: SourceFile) -> tuple[str, ...]:
    if sym.kind not in ("function", "method") or sym.is_declaration:
        return ()
    name = _exported_name(sym)
    if name is None or file.parsed.file_info.is_test or not _has_c_abi(sym, file):
        return ()
    if any(start <= sym.start_line <= end for start, end in file.rust_test_spans):
        return ()
    return (name,)


def _exported_name(sym: Symbol) -> str | None:
    decorators = [decorator.strip() for decorator in sym.decorators]
    for decorator in decorators:
        written = _EXPORT_NAME_RE.fullmatch(decorator)
        if written is not None:
            literal = _LITERAL_NAME_RE.fullmatch(written["value"])
            return literal["name"] if literal else None
    return sym.name if any(_NO_MANGLE_RE.fullmatch(d) for d in decorators) else None


def _has_c_abi(sym: Symbol, file: SourceFile) -> bool:
    item = "\n".join(file.lines[sym.start_line - 1 : sym.end_line])
    head = re.search(
        rf'(?P<extern>\bextern\s*(?:"(?P<abi>[^"]*)"\s*)?)?\bfn\s+(?:r#)?{re.escape(sym.name)}\b',
        item,
    )
    return head is not None and head["extern"] is not None and head["abi"] in (None, "C")


class _Exposure(NamedTuple):
    modules: frozenset[str]
    links: frozenset[str]


class _Choice(NamedTuple):
    definition: Definition
    linked: bool


def narrow_to_rust_library(
    claims: Iterable[Claim],
    definitions: Mapping[str, list[Definition]],
    parsed_files: dict[str, Any],
    ctx: ResolverContext,
) -> dict[Claim, list[Definition]]:
    index = get_or_build_cargo_workspace_index(ctx)
    if index is None:
        return {}
    exposures = _exposures(ctx.repo_path, parsed_files)
    libraries = _Libraries(Path(str(ctx.repo_path)), index.crates)
    chosen: dict[Claim, _Choice] = {}
    for path, key in claims:
        exposure = exposures.get(path)
        choice = libraries.choose(path, exposure.links, definitions[key]) if exposure else None
        if choice is not None:
            chosen[path, key] = choice
    contested = _contested(chosen, exposures)
    return {
        claim: [choice.definition]
        for claim, choice in chosen.items()
        if choice.linked or claim not in contested
    }


def _exposures(root: Any, parsed_files: dict[str, Any]) -> dict[str, _Exposure]:
    modules: defaultdict[str, set[str]] = defaultdict(set)
    links: defaultdict[str, set[str]] = defaultdict(set)
    for module in module_maps(root, parsed_files):
        for header in module.headers:
            modules[header].add(module.name)
            links[header].update(module.links)
    return {
        header: _Exposure(frozenset(names), frozenset(links[header] - _APPLE_SYSTEM_LIBRARIES))
        for header, names in modules.items()
    }


def _contested(chosen: dict[Claim, _Choice], exposures: dict[str, _Exposure]) -> set[Claim]:
    claimants: defaultdict[tuple[str, int], list[Claim]] = defaultdict(list)
    for claim, choice in chosen.items():
        def_path, definition = choice.definition
        claimants[def_path, definition.start_line].append(claim)
    return {
        claim
        for rivals in claimants.values()
        for claim in rivals
        if any(
            exposures[claim[0]].modules.isdisjoint(exposures[path].modules) for path, _ in rivals
        )
    }


class _Libraries:
    def __init__(self, repo: Path, crates: Iterable[CargoCrate]) -> None:
        self._repo = repo
        self._crates = {_folder(crate): crate for crate in crates}
        self._names = {
            folder: (crate.lib_name or crate.name).replace("-", "_")
            for folder, crate in self._crates.items()
            if _LINKABLE_TYPES.intersection(crate.crate_types)
        }
        self._owners: dict[str, str | None] = {}

    def choose(
        self, header: str, links: frozenset[str], definitions: list[Definition]
    ) -> _Choice | None:
        held = [
            (folder, definition)
            for definition in definitions
            if self._can_export(folder := self._owner(definition[0]), definition[0])
        ]
        around = next((f for f in folders_above(header) if f in self._names), None)
        if links:
            held = [(f, d) for f, d in held if f is not None and self._names[f] in links]
        elif around is not None:
            held = [(f, d) for f, d in held if f == around]
        if len(held) != 1 or held[0][0] is None:
            return None
        return _Choice(held[0][1], bool(links))

    def _owner(self, path: str) -> str | None:
        if path not in self._owners:
            manifest = next(
                (f for f in folders_above(path) if (self._repo / f / "Cargo.toml").is_file()),
                None,
            )
            self._owners[path] = manifest if manifest in self._crates else None
        return self._owners[path]

    def _can_export(self, folder: str | None, path: str) -> bool:
        if folder is None:
            return True
        crate = self._crates[folder]
        if folder not in self._names or crate.source_dir not in folders_above(path):
            return False
        if path in crate.bin_paths or path in crate.reachability_root_paths:
            return False
        apart = (join(folder, name) for name in ("src/bin", "examples", "benches", "tests"))
        scripts = (join(folder, name) for name in ("src/main.rs", "build.rs"))
        return path not in scripts and not set(apart).intersection(folders_above(path))


def _folder(crate: CargoCrate) -> str:
    return crate.src_dir.removesuffix("src").rstrip("/")
