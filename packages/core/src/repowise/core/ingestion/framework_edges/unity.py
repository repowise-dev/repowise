"""Unity scenes, prefabs and assets linked to the C# scripts they use.

Unity attaches a script to an object by the GUID in the script's ``.meta``
file, so no source file names the script. Every asset that uses a script of the
repository becomes an asset node (:func:`~repowise.core.ids.framework_asset_id`)
with an edge to it.

A text asset spells the use ``{fileID: 11500000, guid: <32 hex digits>, type: 3}``:
that file ID is the one Unity gives the script inside every ``.cs``. A binary
asset lists the files it uses in a table at its start, as 16 raw bytes each.

An asset that cannot be read (a Git LFS pointer, an unknown format) or a script
with no ``.meta`` leaves the scripts it may concern marked
:data:`~repowise.core.ids.UNREAD_USES_ATTR`, so dead code does not call them unused.
"""

from __future__ import annotations

import os
import re
from collections import defaultdict
from collections.abc import Iterator
from functools import partial
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from repowise.core.fs_walk import glob_via
from repowise.core.ids import ASSET_NODE_TYPE, UNREAD_USES_ATTR, framework_asset_id

from .base import DetectionContext, FrameworkHandler, _add_edge_if_new
from .scan_cache import scans_of

if TYPE_CHECKING:
    import networkx as nx

    from ..resolvers import ResolverContext

#: Folders of a Unity project that hold scripts and assets. Its other folders
#: are settings and generated state.
_CONTENT_DIRS = ("Assets", "Packages")
#: Asset kinds that can hold a script instance. Materials, meshes and animation
#: clips cannot.
_ASSET_GLOBS = ("*.unity", "*.prefab", "*.asset", "*.controller", "*.playable", "*.preset")

_META_GUID_RE = re.compile(rb"^guid:\s*([0-9a-f]{32})", re.MULTILINE)
_SCRIPT_USE_RE = re.compile(rb"fileID:\s+11500000,\s+guid:\s+([0-9a-f]{32})")
_LFS_POINTER = b"version https://git-lfs.github.com/spec/"

#: Text is scanned in blocks, so a scene of any size costs the same memory. The
#: overlap is longer than one script use.
_BLOCK_BYTES = 1 << 20
_OVERLAP_BYTES = 256
_SNIFF_BYTES = 1024

# The first version of the binary format with its tables ahead of the data, and
# the first with the longer header.
_TABLES_FIRST_VERSION = 9
_LONG_HEADER_VERSION = 22
#: More than any real table; keeps a corrupt header from asking for the whole file.
_MAX_TABLE_BYTES = 64 << 20
# One entry of the used-files table: the end of the previous string, the GUID
# and the entry type (3 is a file imported with a ``.meta``). A lookahead, so
# zero bytes before an entry cannot hide it.
_BINARY_USE_RE = re.compile(rb"(?=\x00(.{16})\x03\x00\x00\x00)", re.DOTALL)


def _project_roots(path_set: set[str], repo_path: Path) -> list[str]:
    """Repo-relative roots (``""`` is the repo) of the Unity projects holding C# files."""
    from ..traverser import is_unity_project_root

    candidates: set[str] = set()
    for path in path_set:
        if not path.endswith(".cs"):
            continue
        parts = path.split("/")
        candidates.update("/".join(parts[:i]) for i, p in enumerate(parts) if p in _CONTENT_DIRS)
    return sorted(c for c in candidates if is_unity_project_root(repo_path / c))


def _binary_uses(head: bytes, handle: Any, size: int) -> set[str]:
    """The GUIDs a binary asset lists as used; ``OSError`` when its header makes no sense."""
    version = int.from_bytes(head[8:12], "big")
    if version >= _LONG_HEADER_VERSION:
        start, tables = 48, int.from_bytes(head[20:24], "big")
        declared = int.from_bytes(head[24:32], "big")
    else:
        start, tables = 20, int.from_bytes(head[0:4], "big")
        declared = int.from_bytes(head[4:8], "big")
    if (
        version < _TABLES_FIRST_VERSION
        or declared != size
        or not 0 < tables <= min(size, _MAX_TABLE_BYTES)
    ):
        raise OSError("not a Unity asset format this reads")
    handle.seek(start)
    # Unity writes each GUID byte with its two hex digits swapped.
    return {
        "".join(f"{byte & 15:x}{byte >> 4:x}" for byte in raw)
        for raw in _BINARY_USE_RE.findall(handle.read(tables))
    }


def _script_uses(asset: Path) -> set[str]:
    """GUIDs of the scripts *asset* uses; ``OSError`` when it cannot be read."""
    with asset.open("rb") as handle:
        head = handle.read(_SNIFF_BYTES)
        if head.startswith(_LFS_POINTER):
            raise OSError("a Git LFS pointer")
        if b"\0" in head:
            return _binary_uses(head, handle, os.fstat(handle.fileno()).st_size)
        uses: set[str] = set()
        block = head
        while block:
            uses.update(guid.decode() for guid in _SCRIPT_USE_RE.findall(block))
            more = handle.read(_BLOCK_BYTES)
            block = block[-_OVERLAP_BYTES:] + more if more else b""
        return uses


def _script_guid(script: Path) -> str | None:
    """The GUID in *script*'s ``.meta`` file."""
    try:
        found = _META_GUID_RE.search(Path(f"{script}.meta").read_bytes())
    except OSError:
        return None
    return found.group(1).decode() if found else None


def _uses_by_asset(
    ctx: ResolverContext, repo_path: Path, root: str
) -> Iterator[tuple[str, set[str] | None]]:
    """``(path, script GUIDs)`` of each asset of a project; ``None`` for an unread one."""
    from repowise.core.analysis.git_cli import clean_blobs

    folders = [repo_path / root / folder for folder in _CONTENT_DIRS]
    # ``*`` spans ``/`` in a git pathspec.
    specs = [
        f"{f.relative_to(repo_path).as_posix()}/{glob}" for f in folders for glob in _ASSET_GLOBS
    ]
    blobs = clean_blobs(str(repo_path), specs)
    scans = scans_of(ctx)
    found = (
        asset
        for folder in folders
        for asset in glob_via(
            ctx.walk_snapshot, folder, _ASSET_GLOBS, prune_nested_git=ctx.prune_nested_git
        )
    )
    for asset in sorted(found):
        path = asset.relative_to(repo_path).as_posix()
        read = partial(_script_uses, asset)
        try:
            # An unread asset is never cached: ``git lfs pull`` leaves its blob id as it was.
            if path in blobs:
                yield path, scans.fact(("unity_script_uses", blobs[path]), read)
            else:
                yield path, read()
        except OSError:
            # A folder can have such a name too (``Packages/io.sentry.unity``).
            if not asset.is_dir():
                yield path, None


def _attached_class(parsed: Any) -> list[str]:
    """The class Unity attaches from *parsed*, the one named after the file.

    Empty when there is none (newer versions take any single class): the edge
    then vouches for the whole file.
    """
    stem = PurePosixPath(parsed.file_info.path).stem
    return [stem] if any(s.kind == "class" and s.name == stem for s in parsed.symbols) else []


def _link_project(
    graph: nx.DiGraph,
    parsed_files: dict[str, Any],
    ctx: ResolverContext,
    repo_path: Path,
    root: str,
) -> int:
    """Draw one project's asset edges and mark the scripts whose uses are not known."""
    folders = tuple(f"{root}/{f}/" if root else f"{f}/" for f in _CONTENT_DIRS)
    scripts = [p for p in ctx.sorted_paths if p.endswith(".cs") and p.startswith(folders)]
    by_guid: dict[str, list[str]] = defaultdict(list)
    no_meta: set[str] = set()
    for path in scripts:
        guid = _script_guid(repo_path / path)
        if guid is None:
            no_meta.add(path)
        else:
            by_guid[guid].append(path)

    count = unread = 0
    linked: set[str] = set()
    for asset, uses in _uses_by_asset(ctx, repo_path, root):
        if uses is None:
            unread += 1
            continue
        used = sorted(path for guid in uses for path in by_guid.get(guid, ()))
        if not used:
            continue
        node = framework_asset_id("unity", asset)
        graph.add_node(node, node_type=ASSET_NODE_TYPE, language="external")
        for path in used:
            count += _add_edge_if_new(graph, node, path, _attached_class(parsed_files[path]))
        linked.update(used)

    # Only a class with a base can be attached to an object or an asset.
    unlinked = [p for p in scripts if p not in linked and parsed_files[p].heritage]
    _mark_unknown_uses(graph, unlinked, no_meta, unread)
    return count


def _mark_unknown_uses(
    graph: nx.DiGraph, unlinked: list[str], no_meta: set[str], unread: int
) -> None:
    """Say on each script no asset links why a use could have been missed, if one could."""
    for path in unlinked:
        if path in no_meta:
            reason = "Its Unity .meta file is missing, so uses in scenes and prefabs are not known"
        elif unread:
            reason = (
                f"{unread} Unity scene, prefab or asset file(s) could not be read "
                "(Git LFS pointer or unknown format) and may use it"
            )
        else:
            continue
        graph.nodes[path][UNREAD_USES_ATTR] = reason


class _UnityAssetHandler:
    def detect(self, dctx: DetectionContext) -> bool:
        return any(p.file_info.language == "csharp" for p in dctx.parsed_files.values())

    def add_edges(
        self,
        graph: nx.DiGraph,
        parsed_files: dict[str, Any],
        ctx: ResolverContext,
        path_set: set[str],
    ) -> int:
        if ctx.repo_path is None:
            return 0
        repo_path = ctx.repo_path.resolve()
        return sum(
            _link_project(graph, parsed_files, ctx, repo_path, root)
            for root in _project_roots(path_set, repo_path)
        )


HANDLERS: list[FrameworkHandler] = [_UnityAssetHandler()]
