"""The string constants a JavaScript or TypeScript file imports by a relative path.

``app.setGlobalPrefix(API_PREFIX)`` or ``@Controller(ROUTES.USERS)``: the text sits in
another module (``export const API_PREFIX = 'api'``, an exported object, enum or class
static). :class:`ImportingStrings` is the file's :class:`..calls.FileStrings` that goes
and reads that module, only when an argument does not resolve in the file alone, and
follows ``export { X } from`` and ``export * from`` a few modules deep.

A name is settled only when its module exports it and assigns it one plain string. A value
that depends on the environment or a call (``process.env.X || 'api'``, ``getPrefix()``)
stays unread, and so does one two ``export *`` modules both declare.

Ceiling: only relative specifiers and ``src/...`` (TypeScript's ``baseUrl`` at the
package) are followed. ``@/constants`` needs the ``paths`` of a tsconfig; reading those is
the upgrade.
"""

from __future__ import annotations

import posixpath
import re
from typing import TYPE_CHECKING

from repowise.core.ingestion.framework_routes_js import js_imports

from ..calls import FileStrings
from ..langs import JS_EXTENSION_RE
from ..strings import JS_SYNTAX, resolve_string, string_constants

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from ..base import ScanContext
    from ..strings import Arg

_NAME_RE = re.compile(r"(?<![\w$.])[A-Za-z_$][\w$]*")
_REEXPORT_RE = re.compile(
    r"""^[ \t]*export\s*(?:\*|\{(?P<names>[^}]*)\})\s*from\s*['"](?P<spec>[^'"]+)['"]""",
    re.MULTILINE,
)
_EXPORT_LIST_RE = re.compile(r"^[ \t]*export\s*\{(?P<names>[^}]*)\}(?!\s*from)", re.MULTILINE)
_LISTED_RE = re.compile(r"(?P<name>[\w$]+)(?:\s+as\s+(?P<alias>[\w$]+))?")
_MODULE_FILES = (".ts", ".tsx", ".js", ".mjs", "/index.ts", "/index.js")
_MAX_REEXPORTS = 4


class ImportingStrings(FileStrings):
    """A file's strings, with the constants it imports read when an argument needs them."""

    __slots__ = ("_ctx", "_imports", "_looked_up")

    def __init__(self, ctx: ScanContext) -> None:
        super().__init__(ctx.content, JS_SYNTAX)
        self._ctx = ctx
        self._imports: dict[str, tuple[str, str]] | None = None
        self._looked_up: set[str] = set()

    def resolve(
        self, args: list[str], arg: Arg, normalize: Callable[[str], str | None] | None = None
    ) -> tuple[list[str], bool]:
        values, refused = super().resolve(args, arg, normalize)
        if refused and self._import_names(args):
            return super().resolve(args, arg, normalize)
        return values, refused

    def _import_names(self, args: Iterable[str]) -> bool:
        """Read the imported constants *args* name, directly or through a local constant."""
        if self._imports is None:
            self._imports = js_imports(self.content)
        found = False
        pending = [name for raw in args for name in _NAME_RE.findall(raw)]
        while pending:
            name = pending.pop()
            if name in self._looked_up:
                continue
            self._looked_up.add(name)
            if name in self._imports and not _declared(self.content, name):
                spec, exported = self._imports[name]
                module = _module_file(self._ctx, self._ctx.rel_path, spec)
                members = _exported(self._ctx, module, exported) if module else None
                for member, text in (members or {}).items():
                    self.constants[name + member] = text
                    found = True
            elif name in self.constants:
                pending += _NAME_RE.findall(self.constants[name])
        return found


def _declared(content: str, name: str) -> bool:
    """Whether *content* also binds *name* itself, so a use may not be the import."""
    return (
        re.search(rf"\b(?:const|let|var)\s+(?:\{{[^}}=]*)?{re.escape(name)}(?![\w$])", content)
        is not None
    )


def _module_file(ctx: ScanContext, importer: str, spec: str) -> str | None:
    """The file *spec* names in *importer*, or None when it is not one of the repo's."""
    if ctx.repo_root is None:
        return None
    if spec.startswith("."):
        base = posixpath.dirname(importer)
    elif spec.startswith("src/") and "/src/" in f"/{importer}":
        base = f"/{importer}".split("/src/", 1)[0][1:]
    else:
        return None
    path = posixpath.normpath(posixpath.join(base, spec))
    if path.startswith(".."):
        return None
    stem = JS_EXTENSION_RE.sub("", path)
    return next(
        (stem + end for end in _MODULE_FILES if (ctx.repo_root / (stem + end)).is_file()), None
    )


def _listed(names: str) -> dict[str, str]:
    """``exported name -> name in the module`` for the inside of an ``export { ... }``."""
    return {
        m.group("alias") or m.group("name"): m.group("name")
        for part in names.split(",")
        if (m := _LISTED_RE.fullmatch(part.strip()))
    }


def _exported(ctx: ScanContext, path: str, name: str, depth: int = 0) -> dict[str, str] | None:
    """``member suffix -> quoted text`` for what *path* exports as *name*.

    The suffix is ``""`` for a string and ``.PREFIX`` for a member of an object, enum or
    class. None when the module does not export the name; empty when it does and no text
    is settled.
    """
    if depth > _MAX_REEXPORTS or ctx.repo_root is None:
        return {}
    try:
        content = (ctx.repo_root / path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    local = _exported_local(content, name)
    if local is not None:
        return _texts(content, local)
    starred: list[dict[str, str]] = []
    for m in _REEXPORT_RE.finditer(content):
        names = _listed(m.group("names")) if m.group("names") is not None else None
        if names is not None and name not in names:
            continue
        target = _module_file(ctx, path, m.group("spec"))
        if target is None:
            continue
        found = _exported(ctx, target, name if names is None else names[name], depth + 1)
        if names is not None:
            return found or {}
        if found is not None:
            starred.append(found)
    if not starred:
        return None
    return starred[0] if len(starred) == 1 else {}


def _exported_local(content: str, name: str) -> str | None:
    """The module's own name for its export *name*, or None when it declares no such export."""
    if name == "default":
        m = re.search(r"^[ \t]*export\s+default\s+([A-Za-z_$][\w$]*)\s*;?[ \t]*$", content, re.M)
        return m.group(1) if m else None
    if re.search(
        rf"^[ \t]*export\s+(?:const\s+enum|const|enum|(?:abstract\s+)?class)\s+{re.escape(name)}(?![\w$])",
        content,
        re.M,
    ):
        return name
    for m in _EXPORT_LIST_RE.finditer(content):
        names = _listed(m.group("names"))
        if name in names:
            return names[name]
    return None


def _texts(content: str, name: str) -> dict[str, str]:
    """The settled strings of *name* in *content*, by member suffix, quoted again."""
    # `CONFIG.prefix = ...` after the declaration: the literal is not the last word.
    if re.search(rf"(?<![\w$.]){re.escape(name)}(?:\.[\w$]+)+\s*=(?![=>])", content):
        return {}
    constants = string_constants(content, JS_SYNTAX)
    out: dict[str, str] = {}
    for key, raw in constants.items():
        if key != name and not key.startswith(name + "."):
            continue
        text = resolve_string(raw, JS_SYNTAX, constants)
        if text is not None and not re.search(r"[$'\\\n]", text):
            out[key[len(name) :]] = f"'{text}'"
    return out


__all__ = ["ImportingStrings"]
