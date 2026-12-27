"""Static mounts: the URL prefixes a server maps onto a repo folder.

A page's ``<script src="/setup/overview.js">`` names a URL, and when the server
serves ``/setup/`` from ``web/public/`` none of :func:`resolve_html_asset`'s
anchors find ``web/public/overview.js``. These are the mounts it can read
without running anything:

* Express: ``app.use('/x', express.static(<dir>))``, and ``app.use(express.static(<dir>))`` at ``/``.
* aiohttp: ``app.router.add_static('/x', <dir>)``.
* Starlette / FastAPI: ``app.mount('/x', StaticFiles(directory=<dir>))``.

``<dir>`` counts only when it is a literal: a string, ``path.join`` /
``path.resolve`` of ``__dirname`` and strings, ``Path(__file__).parent`` with
``/ "a"`` steps, ``os.path.join(os.path.dirname(__file__), "a")``, or a
module-level name assigned one of those. Anything else (a config value, an env
var) is skipped, never guessed, and a folder that holds no indexed file is
dropped, so a mount can only add an edge to a file that exists.
"""

from __future__ import annotations

import posixpath
import re
from typing import TYPE_CHECKING

from ..source_text import decode_source

if TYPE_CHECKING:
    from .context import ResolverContext

_JS_SUFFIXES = (".js", ".mjs", ".cjs", ".ts", ".mts", ".cts")
_GATES = (b"express.static", b"add_static", b"StaticFiles")

_STR = r"""(?:'([^'\n]*)'|"([^"\n]*)"|`([^`$\n]*)`)"""
_JS_DIR = (
    r"(?P<dir>" + _STR + r"|path\.(?:join|resolve)\(\s*__dirname\s*(?:,\s*" + _STR + r"\s*)*\)"
    r"|__dirname\s*\+\s*" + _STR + r")"
)
_EXPRESS = re.compile(
    r"\.use\(\s*(?:(?P<q>['\"`])(?P<prefix>/[^'\"`\n]*)(?P=q)\s*,\s*)?express\.static\(\s*"
    + _JS_DIR
    + r"\s*[,)]"
)

_PY_STR = r"""(?:[rR]?'([^'\n]*)'|[rR]?"([^"\n]*)")"""
_PY_FILE_DIR = (
    r"Path\(\s*__file__\s*\)(?:\.resolve\(\s*\))?(?P<parents>(?:\.parent)+)(?P<steps>(?:\s*/\s*"
    + _PY_STR
    + r")*)"
    r"|os\.path\.join\(\s*os\.path\.dirname\(\s*(?:os\.path\.abspath\(\s*)?__file__\s*\)?\s*\)"
    r"(?P<joins>(?:\s*,\s*" + _PY_STR + r")+)\s*\)"
)
# The lookahead keeps `PUBLIC / "js"` or `"static" + sub` from reading as its first part alone.
_PY_DIR = r"(?P<dir>" + _PY_STR + r"|" + _PY_FILE_DIR + r"|(?P<name>[A-Za-z_]\w*))(?=\s*[,)])"
_AIOHTTP = re.compile(
    r"\badd_static\(\s*(?:prefix\s*=\s*)?" + _PY_STR + r"\s*,\s*(?:path\s*=\s*)?" + _PY_DIR
)
_STARLETTE = re.compile(
    r"\.mount\(\s*(?:path\s*=\s*)?"
    + _PY_STR
    + r"\s*,\s*(?:app\s*=\s*)?StaticFiles\(\s*(?:[^)]*?\b)?directory\s*=\s*"
    + _PY_DIR
)
_PY_ASSIGN = re.compile(
    r"^(?P<name>[A-Za-z_]\w*)\s*(?::[^=\n]*)?=\s*(?P<value>[^\n]+)$", re.MULTILINE
)
_STRINGS = re.compile(_STR)
_PY_STRINGS = re.compile(_PY_STR)


def _strings(pattern: re.Pattern[str], text: str) -> list[str]:
    return [next(g for g in m.groups() if g is not None) for m in pattern.finditer(text)]


def _first(groups: tuple[str | None, ...]) -> str | None:
    return next((g for g in groups if g is not None), None)


def _js_dir(raw: str, here: str) -> list[str]:
    """Candidate repo folders for an Express ``<dir>``: relative to the file, then the repo root."""
    parts = [p.lstrip("/") if raw.startswith("__dirname") else p for p in _strings(_STRINGS, raw)]
    if raw.startswith(("path.", "__dirname")):
        return [posixpath.join(here, *parts)] if parts else [here]
    return [posixpath.join(here, parts[0]), parts[0]] if parts else []


def _py_dir(m: re.Match[str], here: str, names: dict[str, str]) -> list[str]:
    """Candidate repo folders for a Python ``<dir>``, or [] when it is not a literal."""
    raw = m.group("dir")
    if m.group("name") is not None and m.group("name") == raw:
        value = names.get(raw)
        if value is None:
            return []
        inner = re.fullmatch(_PY_DIR.removesuffix(r"(?=\s*[,)])"), value.strip())
        return _py_dir(inner, here, {}) if inner is not None and inner.group("name") is None else []
    if m.group("parents") is not None:
        up = m.group("parents").count(".parent") - 1
        base = here
        for _ in range(up):
            base = posixpath.dirname(base)
        return [posixpath.join(base, *_strings(_PY_STRINGS, m.group("steps") or ""))]
    if m.group("joins") is not None:
        return [posixpath.join(here, *_strings(_PY_STRINGS, m.group("joins")))]
    literal = _strings(_PY_STRINGS, raw)
    return [posixpath.join(here, literal[0]), literal[0]] if literal else []


def _scan(rel: str, text: str) -> list[tuple[str, list[str]]]:
    here = posixpath.dirname(rel)
    found: list[tuple[str, list[str]]] = []
    if rel.endswith(_JS_SUFFIXES):
        for m in _EXPRESS.finditer(text):
            found.append((m.group("prefix") or "/", _js_dir(m.group("dir"), here)))
    elif rel.endswith(".py"):
        names = {a.group("name"): a.group("value") for a in _PY_ASSIGN.finditer(text)}
        for pattern in (_AIOHTTP, _STARLETTE):
            for m in pattern.finditer(text):
                prefix = _first(m.groups()[:2])
                if prefix is not None and prefix.startswith("/"):
                    found.append((prefix, _py_dir(m, here, names)))
    return found


def _read(rel: str, ctx: ResolverContext) -> bytes | None:
    data = ctx.source_map.get(rel) if ctx.source_map else None
    if data is None and ctx.repo_path is not None:
        try:
            data = (ctx.repo_path / rel).read_bytes()
        except OSError:
            return None
    return data


def static_mounts(ctx: ResolverContext) -> tuple[tuple[str, str], ...]:
    """``(url_prefix, repo_folder)`` for every literal static mount, longest prefix first."""
    cached = getattr(ctx, "_static_mounts", None)
    if cached is not None:
        return cached
    dirs = {posixpath.dirname(p) for p in ctx.path_set}
    folders = set()
    for d in dirs:
        while d:
            folders.add(d)
            d = posixpath.dirname(d)
    mounts: set[tuple[str, str]] = set()
    for rel in ctx.sorted_paths:
        if not rel.endswith((*_JS_SUFFIXES, ".py")):
            continue
        data = _read(rel, ctx)
        if not data or not any(g in data for g in _GATES):
            continue
        for prefix, candidates in _scan(rel, decode_source(data)):
            for folder in candidates:
                folder = posixpath.normpath(folder)
                # a folder outside the repo, or holding no indexed file, adds nothing
                if folder in folders:
                    mounts.add(("/" + prefix.strip("/"), folder))
                    break
    result = tuple(sorted(mounts, key=lambda m: (-len(m[0]), m)))
    ctx._static_mounts = result  # type: ignore[attr-defined]
    return result


def resolve_mounted(tail: str, ctx: ResolverContext) -> str | None:
    """The file a mount serves for the root-relative URL ``/<tail>``, when exactly one mount's folder has it."""
    url = "/" + tail
    hits = set()
    for prefix, folder in static_mounts(ctx):
        if prefix == "/":
            rest = tail
        elif url.startswith(prefix + "/"):
            rest = url[len(prefix) + 1 :]
        else:
            continue
        candidate = posixpath.normpath(posixpath.join(folder, rest))
        if candidate in ctx.path_set:
            hits.add(candidate)
    return hits.pop() if len(hits) == 1 else None
