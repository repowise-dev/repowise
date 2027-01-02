"""JavaScript files a script loads by a path it computes: ``require(`./handlers/${name}`)``.

The import graph has no edge for such a load, and the name may come from outside the
repository (the command line, a request), so each file the path can mean is used. A
``require`` the script declares itself loads nothing, as for a path written out.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Collection, Iterator, Mapping
from typing import TYPE_CHECKING

from ...ingestion.extractors.imports.own_require import is_own_require
from ...ingestion.framework_routes_js import call_arg_spans
from ...ingestion.source_mask import mask_source
from .load_time_calls import _parse
from .mentions import _is_js_ts

if TYPE_CHECKING:
    from tree_sitter import Node

_LOAD = r"(?<![\w$.])(?:require(?:\.resolve)?|import)\s*(?=\()"
_LOAD_RE = re.compile(_LOAD)
#: A load whose argument is more than one quoted path, so the file is worth a closer look.
_NOT_LITERAL_RE = re.compile(rf"{_LOAD}\(\s*(?!'[^'\n]*'\s*[,)]|\"[^\"\n]*\"\s*[,)])")
#: Stands in a path for a part that is computed.
_COMPUTED = "\x01"
_STRING = r"'[^'\n]*'|\"[^\"\n]*\"|`[^`]*`"
_GROUP_RE = re.compile(rf"({_STRING})|\([^()]*\)")
#: One term of a concatenation: a string, or anything else up to the next ``+``.
_TERM_RE = re.compile(rf"(?:{_STRING}|[^+'\"`])+")
_HOLE_RE = re.compile(r"\$\{[^{}]*\}")
#: ``path.join(__dirname, 'handlers', name)``, up to its arguments.
_JOIN_RE = re.compile(r"(?:\w+\s*\.\s*)?(?:join|resolve)\s*(?=\()")
#: What a script may be written in to be loaded under each suffix a path ends with.
_WRITTEN_IN = {".js": r"\.(?:js|jsx|ts|tsx)", ".mjs": r"\.m[jt]s", ".cjs": r"\.c[jt]s"}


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
        for written in _computed_paths(blob.decode("utf-8", "replace"), path):
            pattern = _path_pattern(posixpath.dirname(path), written)
            found.update(p for p in scripts if p != path and pattern.fullmatch(p))
    return found


def _computed_paths(source: str, path: str) -> Iterator[str]:
    """Each relative path a load in *source* computes, :data:`_COMPUTED` where it does."""
    if _NOT_LITERAL_RE.search(source) is None:
        return
    suffix = posixpath.splitext(path)[1]
    text, source = source, mask_source(source, suffix)
    code = mask_source(source, suffix, strings=True)
    root: Node | None = None
    for load in _LOAD_RE.finditer(code):
        arguments = _arguments(source, load.end())
        written = _path_text(arguments[0]) if arguments else ""
        if _COMPUTED in written and written.startswith(("./", "../")):
            # Parsed only now: few scripts get here.
            if root is None:
                root = _parse(path, {path: text.encode()}, None)
            if root is None or not _is_own(root, text, load):
                yield written


def _is_own(root: Node, text: str, load: re.Match[str]) -> bool:
    """Whether *load* in *text*, parsed as *root*, calls a ``require`` of the file's own."""
    at = len(text[: load.start()].encode())
    name = root.descendant_for_byte_range(at, at)
    return load[0].startswith("require") and name is not None and is_own_require(name)


def _arguments(source: str, paren: int) -> list[str]:
    return [source[a:b].strip() for a, b in call_arg_spans(source, paren) or ()]


def _path_text(expression: str) -> str:
    """The path *expression* builds: its written text, :data:`_COMPUTED` for the rest."""
    join = _JOIN_RE.match(expression)
    if join is not None:
        folder, *rest = _arguments(expression, join.end()) or [""]
        if folder != "__dirname":
            return ""
        return "/".join([".", *(_path_text(part).strip("/") for part in rest)])
    # A group is one term, whatever is written in it.
    expression = _GROUP_RE.sub(lambda m: m[1] or "x", expression)
    return "".join(_term_text(term.strip()) for term in _TERM_RE.findall(expression))


def _term_text(term: str) -> str:
    if term == "__dirname":
        return "."
    if re.fullmatch(_STRING, term) is None:
        return _COMPUTED
    own = re.sub(r"^`\$\{\s*__dirname\s*\}", "`.", term)
    return _HOLE_RE.sub(_COMPUTED, own[1:-1]) if term[0] == "`" else term[1:-1]


def _path_pattern(folder: str, written: str) -> re.Pattern[str]:
    """What matches the repository paths that *written*, in a script of *folder*, can mean."""
    path = posixpath.normpath(posixpath.join(folder, written))
    path, suffix = posixpath.splitext(path)
    # A suffix that is not a module's own is part of the name: ``./${name}.handler``.
    end = _WRITTEN_IN.get(suffix) or rf"{_pattern(suffix)}(?:\.\w+)?"
    return re.compile(_pattern(path) + end)


def _pattern(text: str) -> str:
    """*text* as a pattern, each computed part one name or a piece of one."""
    first, *rest = re.split(f"{_COMPUTED}+", text)
    # Atomic up to each written piece, so no path is tried twice; the last part is open.
    between = "".join(f"(?>[^/]+?{re.escape(piece)})" for piece in rest if piece)
    return re.escape(first) + between + ("[^/]+" if rest and not rest[-1] else "")
