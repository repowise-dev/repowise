"""JavaScript files a script loads by a path it computes: ``require(`./handlers/${name}`)``.

The import graph has no edge for such a load, and the name may come from outside the
repository (the command line, a request), so each file the path can mean is used.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Collection, Iterator, Mapping

from ...ingestion.framework_routes_js import call_arg_spans
from ...ingestion.source_mask import mask_source
from .mentions import _is_js_ts

_LOAD = r"(?<![\w$.])(?:require(?:\.resolve)?|import)\s*(?=\()"
_LOAD_RE = re.compile(_LOAD)
#: A load whose argument is more than one quoted path, so the file is worth a closer look.
_NOT_LITERAL_RE = re.compile(rf"{_LOAD}\(\s*(?!'[^'\n]*'\s*[,)]|\"[^\"\n]*\"\s*[,)])")
_LITERAL_RE = re.compile(r"'([^'\n]*)'|\"([^\"\n]*)\"")
_HOLE_RE = re.compile(r"\$\{[^{}]*\}")
_GROUP_RE = re.compile(r"\([^()]*\)")
#: ``path.join(__dirname, 'handlers', name)``, up to its arguments.
_JOIN_RE = re.compile(r"(?:\w+\s*\.\s*)?(?:join|resolve)\s*(?=\()")
#: The script's own folder, written before a path: ``__dirname + '/handlers/'``.
_OWN_FOLDER_RE = re.compile(r"^(?:(`)\$\{\s*__dirname\s*\}|__dirname\s*\+\s*(['\"]))/")
_JS_SUFFIX_RE = re.compile(r"\.[cm]?js$")


def files_loaded_by_computed_path(
    judged: Collection[str], source_map: Mapping[str, bytes]
) -> set[str]:
    """The *judged* files a script of *source_map* may load by a path it computes.

    The path must be relative and start with written text. Ceiling: a path that is a
    variable as a whole, or starts with an alias (``@/views/``), marks nothing.
    """
    scripts = [p for p in judged if _is_js_ts(p)]
    if not scripts:
        return set()
    found: set[str] = set()
    for path, blob in source_map.items():
        if not _is_js_ts(path) or not (b"require" in blob or b"import" in blob):
            continue
        for parts in _computed_paths(blob.decode("utf-8", "replace"), path):
            pattern = _path_pattern(posixpath.dirname(path), parts)
            found.update(p for p in scripts if p != path and pattern.fullmatch(p))
    return found


def _computed_paths(source: str, path: str) -> Iterator[list[str]]:
    """For each load in *source*, the written text before, between and after the computed parts."""
    if _NOT_LITERAL_RE.search(source) is None:
        return
    source = mask_source(source, posixpath.splitext(path)[1])
    for load in _LOAD_RE.finditer(source):
        arguments = _arguments(source, load.end())
        parts = _written_parts(arguments[0]) if arguments else []
        if len(parts) > 1 and parts[0].startswith(("./", "../")):
            yield parts


def _arguments(source: str, paren: int) -> list[str]:
    return [source[a:b].strip() for a, b in call_arg_spans(source, paren) or ()]


def _written_parts(expression: str) -> list[str]:
    """The written text of a path *expression*, cut where a part is computed."""
    join = _JOIN_RE.match(expression)
    if join is not None:
        folder, *rest = _arguments(expression, join.end()) or [""]
        if folder != "__dirname":
            return []
        # An argument that is one literal is written, any other one is computed.
        words = [m[1] or m[2] or "" if (m := _LITERAL_RE.fullmatch(a)) else "${}" for a in rest]
        return _HOLE_RE.split("/".join([".", *(word.strip("/") for word in words)]))
    expression = _OWN_FOLDER_RE.sub(r"\1\2./", expression)
    if expression.startswith("`"):
        return _HOLE_RE.split(expression.strip("`"))
    # ``'./kinds/' + (name || 'plain')``: text in a group is no part of the path.
    expression = _GROUP_RE.sub("name", expression)
    literals = list(_LITERAL_RE.finditer(expression))
    if not literals or literals[0].start() or "+" not in expression:
        return []
    parts = [m[1] or m[2] or "" for m in literals]
    return parts if literals[-1].end() == len(expression) else [*parts, ""]


def _path_pattern(folder: str, parts: list[str]) -> re.Pattern[str]:
    """What matches the repository paths that *parts*, written in *folder*, can mean."""
    first, *between, last = parts
    start = posixpath.normpath(posixpath.join(folder, posixpath.dirname(first)))
    start = "" if start == "." else f"{start}/"
    computed = "".join(f"[^/]+{re.escape(text)}" for text in between) + "[^/]+"
    # A TypeScript source is loaded as the ``.js`` it compiles to.
    end = re.escape(_JS_SUFFIX_RE.sub("", last))
    name = re.escape(posixpath.basename(first))
    return re.compile(rf"{re.escape(start)}{name}{computed}{end}(?:\.\w+)?")
