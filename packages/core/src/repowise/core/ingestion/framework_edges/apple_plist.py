"""Apple ``Info.plist`` and Interface Builder (``.storyboard``/``.xib``) root edges.

iOS and macOS instantiate extension principal classes, scene delegates, app
principal classes, and storyboard/xib ``customClass`` types by name at runtime.
No Swift or Objective-C source file imports or calls those classes directly, so
the dead-code pass would otherwise report them as unreachable files.
"""

from __future__ import annotations

import logging
import plistlib
import re
from collections.abc import Iterator
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from repowise.core.fs_walk import glob_via

from ..framework_facts import APPLE
from ..resolvers import ResolverContext
from .base import DetectionContext, FrameworkHandler, anchor_edge

if TYPE_CHECKING:
    import networkx as nx

logger = logging.getLogger(__name__)

_APPLE_LANGUAGES = ("swift", "objectivec")
_APPLE_SOURCE_SUFFIXES = (".swift", ".m", ".mm")

_PLIST_CLASS_KEYS = frozenset(
    {
        "NSExtensionPrincipalClass",
        "NSPrincipalClass",
        "UISceneDelegateClassName",
        "NSExtensionClass",
    }
)

_IDENT_RE = re.compile(r"^[A-Za-z_]\w*$")
_IB_TAG_RE = re.compile(r"""<[^>]*\bcustomClass\s*=\s*['"][^'"]+['"][^>]*>""")
_CUSTOM_CLASS_RE = re.compile(r"""\bcustomClass\s*=\s*['"]([A-Za-z_]\w*)['"]""")
_CUSTOM_MODULE_RE = re.compile(r"""\bcustomModule\s*=\s*['"]([A-Za-z_]\w*)['"]""")


def _has_apple_sources(parsed_files: dict[str, Any]) -> bool:
    return any(
        path.endswith(_APPLE_SOURCE_SUFFIXES) or parsed.file_info.language in _APPLE_LANGUAGES
        for path, parsed in parsed_files.items()
    )


def _strip_module_prefix(raw_name: str) -> tuple[str, str | None] | None:
    """Strip ``$(PRODUCT_MODULE_NAME).`` or ``ModuleName.`` from a plist class value."""
    val = raw_name.strip()
    if not val:
        return None
    module_hint: str | None = None
    if "." in val:
        prefix, class_name = val.rsplit(".", 1)
        prefix = prefix.strip()
        class_name = class_name.strip()
        if prefix and "$" not in prefix:
            module_hint = prefix
    else:
        class_name = val
    if not _IDENT_RE.fullmatch(class_name):
        return None
    return class_name, module_hint


def _iter_plist_class_refs(obj: Any) -> Iterator[tuple[str, str | None]]:
    """Yield ``(class_name, module_hint)`` from nested plist dicts and lists."""
    if isinstance(obj, dict):
        for key, value in obj.items():
            if key in _PLIST_CLASS_KEYS and isinstance(value, str):
                parsed = _strip_module_prefix(value)
                if parsed is not None:
                    yield parsed
            else:
                yield from _iter_plist_class_refs(value)
    elif isinstance(obj, list):
        for item in obj:
            yield from _iter_plist_class_refs(item)


def _read_plist_refs(plist_path: Path) -> list[tuple[str, str | None]]:
    """Read class references from an XML plist; skip binary plists safely."""
    try:
        raw = plist_path.read_bytes()
    except OSError:
        return []
    if raw.startswith(b"bplist"):
        logger.debug("Skipping binary plist %s", plist_path)
        return []
    try:
        data = plistlib.loads(raw)
    except Exception:
        logger.debug("Skipping unreadable plist %s", plist_path, exc_info=True)
        return []
    return list(_iter_plist_class_refs(data))


def _read_ib_refs(ib_path: Path) -> list[tuple[str, str | None]]:
    """Read ``(customClass, customModule)`` pairs from a ``.storyboard`` or ``.xib``."""
    try:
        text = ib_path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return []
    refs: list[tuple[str, str | None]] = []
    for tag_match in _IB_TAG_RE.finditer(text):
        tag = tag_match.group(0)
        cls_match = _CUSTOM_CLASS_RE.search(tag)
        if not cls_match:
            continue
        mod_match = _CUSTOM_MODULE_RE.search(tag)
        refs.append((cls_match.group(1), mod_match.group(1) if mod_match else None))
    return refs


def _build_apple_class_index(
    parsed_files: dict[str, Any], path_set: set[str]
) -> dict[str, list[str]]:
    """Map declared Swift/Objective-C class names to repo-relative source files."""
    index: dict[str, list[str]] = {}
    for path, parsed in parsed_files.items():
        if path not in path_set or parsed.file_info.language not in _APPLE_LANGUAGES:
            continue
        seen_in_file: set[str] = set()
        for sym in parsed.symbols:
            if sym.kind in ("class", "interface") and sym.name not in seen_in_file:
                seen_in_file.add(sym.name)
                index.setdefault(sym.name, []).append(path)
    return index


def _common_dir_depth(ref_parts: tuple[str, ...], candidate_parts: tuple[str, ...]) -> int:
    depth = 0
    for a, b in zip(ref_parts, candidate_parts, strict=False):
        if a != b:
            break
        depth += 1
    return depth


def _resolve_apple_class(
    class_name: str,
    candidates: list[str],
    ref_rel: str,
    module_hint: str | None,
) -> list[str]:
    """Resolve *class_name* to target source file(s), or empty list if ambiguous."""
    if not candidates:
        return []
    if len(candidates) == 1:
        return candidates

    if module_hint:
        by_module = [c for c in candidates if module_hint in PurePosixPath(c).parts[:-1]]
        if len(by_module) == 1:
            return by_module
        if len(by_module) > 1:
            candidates = by_module

    ref_dirs = PurePosixPath(ref_rel).parts[:-1]
    best_depth = 0
    matched: list[str] = []
    for candidate in candidates:
        depth = _common_dir_depth(ref_dirs, PurePosixPath(candidate).parts[:-1])
        if depth > best_depth:
            best_depth = depth
            matched = [candidate]
        elif depth == best_depth and depth > 0:
            matched.append(candidate)

    if len(matched) == 1:
        return matched
    if len(matched) > 1:
        # Allow a single Objective-C .h/.m pair for the same class in the same folder.
        stems = {PurePosixPath(c).with_suffix("") for c in matched}
        if len(stems) == 1:
            return matched

    logger.debug(
        "Ambiguous Apple class reference %r from %s (module=%r): %s",
        class_name,
        ref_rel,
        module_hint,
        candidates,
    )
    return []


def _iter_reference_files(root: Path, ctx: ResolverContext) -> Iterator[tuple[Path, str, bool]]:
    """Yield ``(path, rel_path, is_plist)`` for plists, storyboards, and xibs."""
    seen: set[Path] = set()
    for pattern, is_plist in (
        ("Info.plist", True),
        ("*-Info.plist", True),
        ("*.storyboard", False),
        ("*.xib", False),
    ):
        for file_path in glob_via(
            ctx.walk_snapshot, root, pattern, prune_nested_git=ctx.prune_nested_git
        ):
            if file_path in seen:
                continue
            seen.add(file_path)
            try:
                rel = file_path.relative_to(root).as_posix()
            except ValueError:
                continue
            yield file_path, rel, is_plist


def _add_apple_edges(
    graph: nx.DiGraph,
    parsed_files: dict[str, Any],
    path_set: set[str],
    ctx: ResolverContext,
) -> int:
    if ctx.repo_path is None:
        return 0
    class_index = _build_apple_class_index(parsed_files, path_set)
    if not class_index:
        return 0

    root = ctx.repo_path.resolve()
    count = 0
    for file_path, ref_rel, is_plist in _iter_reference_files(root, ctx):
        refs = _read_plist_refs(file_path) if is_plist else _read_ib_refs(file_path)
        for class_name, module_hint in refs:
            candidates = class_index.get(class_name, [])
            for target in _resolve_apple_class(class_name, candidates, ref_rel, module_hint):
                count += anchor_edge(graph, APPLE, target)
                node = graph.nodes.get(target)
                if node is not None:
                    node["is_entry_point"] = True
    return count


class _ApplePlistHandler:
    def detect(self, dctx: DetectionContext) -> bool:
        return _has_apple_sources(dctx.parsed_files)

    def add_edges(
        self,
        graph: nx.DiGraph,
        parsed_files: dict[str, Any],
        ctx: ResolverContext,
        path_set: set[str],
    ) -> int:
        return _add_apple_edges(graph, parsed_files, path_set, ctx)


HANDLERS: list[FrameworkHandler] = [_ApplePlistHandler()]
