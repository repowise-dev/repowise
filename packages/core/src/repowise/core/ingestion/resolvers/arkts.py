"""HarmonyOS ArkTS (``.ets``) import resolution.

Extends TypeScript / JavaScript import resolution with:

* ``.ets`` / ``/index.ets`` / ``/Index.ets`` and ``.d.ets`` / ``.d.ts``
  extension probing for relative imports;
* local ``file:`` package mappings declared in the nearest enclosing
  ``oh-package.json5`` (e.g. ``"libspektralab.so": "file:./src/main/cpp/types/libspektralab"``
  or workspace HAR/HSP dependencies), resolving bare package names via the
  target package's ``oh-package.json5`` ``main`` / ``types`` entry as well as
  subpath imports (``pkg/src/main/ets/Foo``);
* fallback to :func:`~.typescript.resolve_ts_js_import` for standard TS/JS
  aliases and external SDK imports (``@kit.*``, ``@ohos.*``).
"""

from __future__ import annotations

import json
import posixpath
import re
from pathlib import Path
from typing import Any

from repowise.core.config_text import load_json

from .context import ResolverContext
from .typescript import resolve_ts_js_import

_ARKTS_RELATIVE_EXTS: tuple[str, ...] = (
    ".ets",
    ".d.ets",
    ".ts",
    ".tsx",
    ".mts",
    ".cts",
    ".d.ts",
    ".js",
    ".jsx",
    "/Index.ets",
    "/index.ets",
    "/index.d.ets",
    "/index.ts",
    "/index.tsx",
    "/index.d.ts",
    "/index.js",
    "/index.jsx",
)

_OH_DEP_SECTIONS: tuple[str, ...] = (
    "dependencies",
    "devDependencies",
    "dynamicDependencies",
    "overrides",
)

_JSON5_TOKEN_RE = re.compile(
    r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|//[^\r\n]*|/\*[\s\S]*?\*/'
)
_TRAILING_COMMA_RE = re.compile(r",(\s*[}\]])")
_UNQUOTED_KEY_RE = re.compile(r'([{\[,]\s*)([A-Za-z_$][\w$]*)(\s*:)')
_JSON_STRING_RE = re.compile(r'"(?:\\.|[^"\\])*"')


def _fix_structure(segment: str) -> str:
    """Drop trailing commas and quote bare keys in text that holds no string."""
    segment = _TRAILING_COMMA_RE.sub(r"\1", segment)
    return _UNQUOTED_KEY_RE.sub(r'\1"\2"\3', segment)


def parse_json5(text: str, source: str | Path) -> dict[str, Any] | None:
    """Parse a JSON5 object (comments, trailing commas, single quotes, bare keys).

    Returns ``None`` on malformed input rather than raising so a broken
    manifest never aborts graph construction.
    """
    try:
        parsed = load_json(text, source)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        pass

    def _replace(match: re.Match[str]) -> str:
        tok = match.group(0)
        if tok.startswith(("//", "/*")):
            return ""
        if tok.startswith("'"):
            inner = tok[1:-1].replace('\\"', '"').replace('"', '\\"').replace("\\'", "'")
            return f'"{inner}"'
        return tok

    cleaned = _JSON5_TOKEN_RE.sub(_replace, text)
    # Comments are gone and every string is double-quoted now, so the key and
    # trailing-comma rewrites run only on the text between strings: a value
    # such as "Hello, world: demo" must come through unchanged.
    parts: list[str] = []
    last = 0
    for match in _JSON_STRING_RE.finditer(cleaned):
        parts.append(_fix_structure(cleaned[last : match.start()]))
        parts.append(match.group(0))
        last = match.end()
    parts.append(_fix_structure(cleaned[last:]))
    cleaned = "".join(parts)
    try:
        parsed = load_json(cleaned, source)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _probe_path(base_posix: str, path_set: set[str]) -> str | None:
    """Resolve *base_posix* against *path_set* directly or with ArkTS/TS extensions."""
    norm = posixpath.normpath(base_posix)
    if norm in path_set:
        return norm
    for ext in _ARKTS_RELATIVE_EXTS:
        candidate = norm + ext
        if candidate in path_set:
            return candidate
    return None


def _load_oh_package(ctx: ResolverContext, rel_manifest: str) -> dict[str, Any] | None:
    """Read and cache a parsed ``oh-package.json5`` by repo-relative path."""
    cache: dict[str, dict[str, Any] | None] = ctx.__dict__.setdefault("_oh_package_cache", {})
    if rel_manifest in cache:
        return cache[rel_manifest]
    if ctx.repo_path is None:
        cache[rel_manifest] = None
        return None
    disk_path = ctx.repo_path / rel_manifest
    try:
        data = parse_json5(disk_path.read_text(encoding="utf-8", errors="ignore"), disk_path)
    except OSError:
        data = None
    cache[rel_manifest] = data
    return data


def _resolve_package_entry(pkg_dir: str, subpath: str, ctx: ResolverContext) -> str | None:
    """Resolve either *subpath* or the default entry inside *pkg_dir*."""
    if subpath:
        return _probe_path(posixpath.join(pkg_dir, subpath), ctx.path_set)

    manifest_rel = posixpath.normpath(posixpath.join(pkg_dir, "oh-package.json5"))
    data = _load_oh_package(ctx, manifest_rel)
    if data:
        for field in ("main", "types"):
            entry = data.get(field)
            if isinstance(entry, str) and entry.strip():
                resolved = _probe_path(posixpath.join(pkg_dir, entry.strip()), ctx.path_set)
                if resolved is not None:
                    return resolved
    return _probe_path(pkg_dir, ctx.path_set)


def _match_oh_dependency(
    module_path: str,
    manifest_dir: str,
    data: dict[str, Any],
    ctx: ResolverContext,
) -> str | None:
    """Resolve *module_path* against local ``file:`` dependencies in *data*."""
    for section in _OH_DEP_SECTIONS:
        deps = data.get(section)
        if not isinstance(deps, dict):
            continue
        for dep_name, dep_spec in deps.items():
            if not isinstance(dep_name, str) or not isinstance(dep_spec, str):
                continue
            if not dep_spec.startswith("file:"):
                continue
            if module_path == dep_name:
                subpath = ""
            elif module_path.startswith(dep_name + "/"):
                subpath = module_path[len(dep_name) + 1 :]
            else:
                continue
            rel_target = dep_spec[len("file:") :].strip()
            target_dir = posixpath.normpath(posixpath.join(manifest_dir, rel_target))
            resolved = _resolve_package_entry(target_dir, subpath, ctx)
            if resolved is not None:
                return resolved
    return None


def _resolve_via_oh_package(
    module_path: str,
    importer_path: str,
    ctx: ResolverContext,
) -> str | None:
    """Walk upward from *importer_path* through enclosing ``oh-package.json5`` manifests."""
    if ctx.repo_path is None:
        return None
    cur = Path(importer_path).parent
    while True:
        cur_posix = cur.as_posix()
        manifest_rel = "oh-package.json5" if cur_posix in ("", ".") else f"{cur_posix}/oh-package.json5"
        data = _load_oh_package(ctx, manifest_rel)
        if data is not None:
            resolved = _match_oh_dependency(module_path, "" if cur_posix == "." else cur_posix, data, ctx)
            if resolved is not None:
                return resolved
        if cur_posix in ("", "."):
            break
        cur = cur.parent
    return None


def resolve_arkts_import(module_path: str, importer_path: str, ctx: ResolverContext) -> str | None:
    """Resolve an ArkTS import specifier to a repo-relative path or external node."""
    if module_path.startswith("."):
        importer_dir = Path(importer_path).parent.as_posix()
        base = posixpath.normpath(posixpath.join("" if importer_dir == "." else importer_dir, module_path))
        resolved = _probe_path(base, ctx.path_set)
        if resolved is not None:
            return resolved
        return resolve_ts_js_import(module_path, importer_path, ctx)

    oh_resolved = _resolve_via_oh_package(module_path, importer_path, ctx)
    if oh_resolved is not None:
        return oh_resolved

    return resolve_ts_js_import(module_path, importer_path, ctx)
