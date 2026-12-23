"""Which files of a package ``import p.*`` brings into use.

The import opens every name the package declares, and the file depends on the
ones it writes. An edge to the rest of the package says nothing about the file.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from ..source_mask import drop_jvm_comments
from ..source_text import source_text

if TYPE_CHECKING:
    from .context import ResolverContext
    from .jvm_workspace import JvmWorkspaceIndex

_WORD = re.compile(r"[^\W\d][\w$]*")

# Kotlin functions a file calls without writing their name: operators, indexing,
# ``in``, ``for``, destructuring, ``by`` and a call of a value.
_KOTLIN_CONVENTIONS = frozenset(
    {
        *("unaryPlus", "unaryMinus", "not", "inc", "dec", "plus", "minus", "times", "div", "rem"),
        *("plusAssign", "minusAssign", "timesAssign", "divAssign", "remAssign"),
        *("rangeTo", "rangeUntil", "contains", "compareTo", "equals", "get", "set", "invoke"),
        *("iterator", "next", "hasNext", "getValue", "setValue", "provideDelegate"),
        *(f"component{n}" for n in range(1, 10)),
    }
)

_CACHE_KEY = "_jvm_written_names"


def wildcard_files(
    pkg_fqn: str, importer_path: str, jvm_index: JvmWorkspaceIndex, ctx: ResolverContext
) -> tuple[str, ...] | None:
    """The files of *pkg_fqn* that declare a name *importer_path* writes.

    None when the package is not the repository's. Every file of it when the
    importer's text cannot be read, and always a file whose names the scan did not find.
    """
    package = jvm_index.packages.get(pkg_fqn)
    if package is None:
        return None
    names = _written_names(importer_path, ctx)
    if names is None:
        return package.files
    used: set[str] = set()
    read = {path for path in package.files if path.endswith("package-info.java")}
    for name, paths in package.exported_top_level.items():
        read.update(paths)
        if name in names:
            used.update(paths)
    return tuple(
        p for p in package.files if p in used or p not in read or _kotlin_facade(p) in names
    )


def _kotlin_facade(path: str) -> str | None:
    """``UtilKt``, the class Java calls the functions of ``Util.kt`` and ``util.kt`` through.

    Ceiling: a file that renames its class with ``@file:JvmName`` is not known by that name.
    """
    stem, dot, extension = path.rpartition("/")[2].rpartition(".")
    return f"{stem[:1].upper()}{stem[1:]}Kt" if dot and extension == "kt" else None


def _written_names(path: str, ctx: ResolverContext) -> frozenset[str] | None:
    """The words of *path* outside its comments, None when it cannot be read.

    Strings count: a Kotlin template reads names. Only the last file is kept,
    since a file's imports are resolved together.
    """
    kept = getattr(ctx, _CACHE_KEY, None)
    if kept is not None and kept[0] == path:
        return kept[1]
    text = source_text(path, (ctx.repo_path / path) if ctx.repo_path else path, ctx.source_map)
    names = None
    if text is not None:
        names = frozenset(_WORD.findall(drop_jvm_comments(text)))
        if path.endswith((".kt", ".kts")):
            names |= _KOTLIN_CONVENTIONS
    setattr(ctx, _CACHE_KEY, (path, names))
    return names
